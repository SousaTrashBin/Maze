"""Recognize source-declared infrastructure addresses during ingestion."""

import re
from ipaddress import IPv4Address, ip_address
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode


def _literal_syslog_address(value: str) -> bool:
    if not re.fullmatch(
        r"(?:tcp|udp|tcp\+tls|unix|unixgram)://[^\s\x00-\x1f\x7f${}<>\\?#@%]+", value
    ):
        return False
    try:
        address = urlsplit(value)
        if address.scheme in {"unix", "unixgram"}:
            return not address.netloc and address.path.startswith("/") and len(address.path) > 1
        if address.path or not re.fullmatch(
            r"(?:\[[0-9a-fA-F:.]+\]|[a-zA-Z0-9.-]+)(?::[0-9]+)?", address.netloc
        ):
            return False
        host, port = address.hostname, address.port
        if not host or port == 0:
            return False
        if ":" in host or re.fullmatch(r"[0-9.]+", host):
            ip_address(host)
            return True
        return len(host) <= 253 and all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in host.removesuffix(".").split(".")
        )
    except ValueError:
        return False


def probe_and_syslog_lines(relative_path: str, content: str) -> frozenset[int]:
    """Exclude recognized local probes and Compose syslog destinations."""
    return _masked_endpoint_lines(content, _probe_and_syslog_scalars(relative_path, content))


def infrastructure_endpoint_lines(relative_path: str, content: str) -> frozenset[int]:
    """Mask all recognized infrastructure scalars before checking endpoint siblings."""
    return _masked_endpoint_lines(
        content,
        _probe_and_syslog_scalars(relative_path, content)
        + _container_image_scalars(relative_path, content),
    )


def _probe_and_syslog_scalars(relative_path: str, content: str) -> list[ScalarNode]:
    path = Path(relative_path)
    if path.suffix not in {".yaml", ".yml"}:
        return []
    try:
        root = yaml.compose(content, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        return []

    seen: set[int] = set()

    def unambiguous(node: Node) -> bool:
        # Alias marks point at anchors, so they cannot safely mask the use-site scalar.
        if id(node) in seen:
            return False
        seen.add(id(node))
        if isinstance(node, MappingNode):
            keys = [key.value for key, _ in node.value if isinstance(key, ScalarNode)]
            return (
                len(keys) == len(node.value)
                and len(set(keys)) == len(keys)
                and "<<" not in keys
                and all(unambiguous(child) for pair in node.value for child in pair)
            )
        if isinstance(node, SequenceNode):
            return all(unambiguous(child) for child in node.value)
        return True

    if root is None or not unambiguous(root):
        return []

    def field(node: Node | None, name: str) -> Node | None:
        return (
            next((v for k, v in node.value if k.value == name), None)
            if isinstance(node, MappingNode)
            else None
        )

    def scalars(node: Node | None) -> list[ScalarNode]:
        values = node.value if isinstance(node, SequenceNode) else [node]
        return (
            [v for v in values if isinstance(v, ScalarNode)]
            if all(isinstance(v, ScalarNode) and v.tag == "tag:yaml.org,2002:str" for v in values)
            else []
        )

    candidates: list[Node | None] = []
    syslog_addresses: list[ScalarNode] = []
    services = field(root, "services")
    if isinstance(services, MappingNode):
        for name, service in services.value:
            test = field(field(service, "healthcheck"), "test")
            values = scalars(test)
            if (
                not isinstance(test, SequenceNode)
                or values
                and values[0].value in {"CMD", "CMD-SHELL"}
            ):
                candidates.append(test)
            logging = field(service, "logging")
            driver = field(logging, "driver")
            address = field(field(logging, "options"), "syslog-address")
            if (
                isinstance(name, ScalarNode)
                and name.tag == "tag:yaml.org,2002:str"
                and re.fullmatch(r"[a-zA-Z0-9._-]+", name.value)
                and isinstance(driver, ScalarNode)
                and driver.tag == "tag:yaml.org,2002:str"
                and driver.value == "syslog"
                and isinstance(address, ScalarNode)
                and address.tag == "tag:yaml.org,2002:str"
                and address.start_mark.line == address.end_mark.line
                and _literal_syslog_address(address.value)
            ):
                syslog_addresses.append(address)
    jobs = field(root, "scrape_configs")
    if isinstance(jobs, SequenceNode):
        for job in jobs.value:
            name = field(job, "job_name")
            configurations = field(job, "static_configs")
            if (
                isinstance(name, ScalarNode)
                and name.value == "prometheus"
                and isinstance(configurations, SequenceNode)
            ):
                candidates.extend(
                    field(configuration, "targets") for configuration in configurations.value
                )
    pattern = r"localhost|\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b"
    exclusions = syslog_addresses
    for candidate in candidates:
        values = scalars(candidate)
        endpoints = [m for scalar in values for m in re.findall(pattern, scalar.value)]
        urls = [url for scalar in values for url in re.findall(r"https?://[^\s\"']+", scalar.value)]
        local_tokens = all(
            len(
                re.findall(
                    r"(?<![\w.-])(?:localhost|127(?:\.[0-9]{1,3}){3})(?![\w.-])", scalar.value
                )
            )
            == len(re.findall(pattern, scalar.value))
            for scalar in values
        )
        try:
            local_addresses = all(v == "localhost" or IPv4Address(v).is_loopback for v in endpoints)
            local_urls = all(
                (host := urlsplit(url).hostname) == "localhost"
                or IPv4Address(host or "").is_loopback
                for url in urls
            )
        except ValueError:
            local_addresses = local_urls = False
        if endpoints and local_tokens and local_addresses and local_urls:
            exclusions.extend(scalar for scalar in values if re.search(pattern, scalar.value))
    return exclusions


def container_image_lines(relative_path: str, content: str) -> frozenset[int]:
    """Ignore only container image scalars; keep endpoint siblings on flow-mapping lines."""
    return _masked_endpoint_lines(content, _container_image_scalars(relative_path, content))


def _container_image_scalars(relative_path: str, content: str) -> list[ScalarNode]:
    if Path(relative_path).suffix not in {".yaml", ".yml"}:
        return []
    try:
        documents = tuple(yaml.compose_all(content, Loader=yaml.SafeLoader))
    except yaml.YAMLError:
        return []

    def field(node: Node | None, name: str) -> Node | None:
        return (
            next((v for k, v in node.value if isinstance(k, ScalarNode) and k.value == name), None)
            if isinstance(node, MappingNode)
            else None
        )

    images: list[ScalarNode] = []
    for document in documents:
        services = field(document, "services")
        if isinstance(services, MappingNode):
            for _, service in services.value:
                image = field(service, "image")
                if isinstance(image, ScalarNode):
                    images.append(image)
        kind = field(document, "kind")
        api = field(document, "apiVersion")
        if not isinstance(kind, ScalarNode) or not isinstance(api, ScalarNode):
            continue
        paths = {
            "Pod": ("spec",),
            "Deployment": ("spec", "template", "spec"),
            "StatefulSet": ("spec", "template", "spec"),
            "DaemonSet": ("spec", "template", "spec"),
            "ReplicaSet": ("spec", "template", "spec"),
            "ReplicationController": ("spec", "template", "spec"),
            "Job": ("spec", "template", "spec"),
            "CronJob": ("spec", "jobTemplate", "spec", "template", "spec"),
        }
        pod = document
        for name in paths.get(kind.value, ()):
            pod = field(pod, name)
        if kind.value not in paths:
            continue
        for name in ("containers", "initContainers", "ephemeralContainers"):
            containers = field(pod, name)
            if isinstance(containers, SequenceNode):
                for container in containers.value:
                    image = field(container, "image")
                    if isinstance(image, ScalarNode):
                        images.append(image)
    return images


def _masked_endpoint_lines(content: str, scalars: list[ScalarNode]) -> frozenset[int]:
    masked = list(content)
    candidates: set[int] = set()
    for scalar in scalars:
        for index in range(scalar.start_mark.index, scalar.end_mark.index):
            if masked[index] not in "\r\n":
                masked[index] = " "
        candidates.update(range(scalar.start_mark.line + 1, scalar.end_mark.line + 2))
    remaining = "".join(masked).splitlines()
    return frozenset(
        line
        for line in candidates
        if line <= len(remaining)
        and not re.search(r"localhost|\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b", remaining[line - 1])
    )
