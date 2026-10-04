import re

def resolve_target(target_str, service_dirs):
    if not target_str or 'localhost' in target_str or '127.0.0.1' in target_str:
        return None
        
    if target_str in service_dirs:
        return target_str
        
    base_target = re.sub(r'-(api|service|client)$', '', target_str).lower()
    
    for d in service_dirs:
        base_dir = re.sub(r'-(api|service|client)$', '', d).lower()
        if base_target in base_dir or base_dir in base_target:
            return d
            
    return target_str

dirs = ['spring-petclinic-customers-service', 'spring-petclinic-vets-service', 'api-gateway', 'visits']
print(resolve_target('customers-api', dirs))
print(resolve_target('vets-service', dirs))
print(resolve_target('localhost:8080', dirs))
print(resolve_target('api-gateway', dirs))
print(resolve_target('visits-client', dirs))
