"""Bound the expanded YAML node tree before construction or traversal."""

import yaml
from yaml.events import AliasEvent, NodeEvent
from yaml.nodes import Node

MAX_ALIAS_NODES = 100_000


class YamlAliasError(yaml.YAMLError):
    """Aliases would make the source unsafe to traverse."""


class BoundedYamlLoader(yaml.SafeLoader):
    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._nodes = 0
        self._alias_nodes = 0
        self._anchor_sizes: dict[Node, int] = {}

    def compose_node(self, parent: Node | None, index: int) -> Node:
        event = self.peek_event()
        start = self._nodes
        node = super().compose_node(parent, index)
        assert node is not None
        if isinstance(event, AliasEvent):
            if node not in self._anchor_sizes:
                raise YamlAliasError("Recursive YAML aliases are unsupported")
            size = self._anchor_sizes[node]
            self._alias_nodes += size
            if self._alias_nodes > MAX_ALIAS_NODES:
                raise YamlAliasError("YAML alias expansion exceeds the supported size")
            self._nodes += size
        else:
            self._nodes += 1
            if isinstance(event, NodeEvent) and event.anchor is not None:
                self._anchor_sizes[node] = self._nodes - start
        return node


def check_yaml_aliases(text: str) -> None:
    if "&" not in text or "*" not in text:
        return
    try:
        for _ in yaml.compose_all(text, Loader=BoundedYamlLoader):
            pass
    except YamlAliasError:
        raise
    except yaml.YAMLError:
        # File-specific parsers own ordinary YAML syntax and coverage.
        pass
