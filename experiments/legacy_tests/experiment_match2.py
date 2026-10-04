import re

def resolve_target(target_str, dirs):
    if not target_str or 'localhost' in target_str or '127.0.0.1' in target_str:
        return None
        
    target_str = target_str.split(':')[0]
    
    if target_str in dirs:
        return target_str
        
    base_target = re.sub(r'-(api|service|client)$', '', target_str).lower()
    
    for d in dirs:
        base_dir = re.sub(r'-(api|service|client)$', '', d).lower()
        if base_target and (base_target in base_dir or base_dir in base_target):
            return d
            
    return target_str

dirs = ['spring-petclinic-customers-service']
print(resolve_target('customers-service:8080', dirs))
