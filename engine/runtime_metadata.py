"""Fixed run/instance.json port; never a caller-selected metadata filename."""
import json
import re
from engine.security_ports import FileScope,SecurityFailure
from engine.runtime_config import parse_json

MAX_BYTES=8192

def document(raw):
    value=parse_json(raw)
    if (type(value) is not dict or set(value)!={'instance_id','port','pid','control_token'}
            or type(value['instance_id']) is not str or not re.fullmatch('[a-f0-9]{32}',value['instance_id'])
            or type(value['port']) is not int or not 1<=value['port']<=65535
            or type(value['pid']) is not int or value['pid']<1
            or type(value['control_token']) is not str or not re.fullmatch('[A-Za-z0-9_-]{32,128}',value['control_token'])):
        raise SecurityFailure()
    return value

class RuntimeMetadata:
    def __init__(self,root,*,scope=None):
        self.scope=scope or FileScope(root,allowed_names={'instance.json'})

    def publish(self,value):
        payload=json.dumps(value,allow_nan=False,separators=(',',':')).encode()
        document(payload)
        if len(payload)>MAX_BYTES:raise SecurityFailure('RESOURCE_LIMIT')
        self.scope.replace('instance.json',payload)

    def read(self):return document(self.scope.read('instance.json',MAX_BYTES))

    def remove_owned(self,instance):
        # Only the currently held writer may call this. Recheck the registered
        # regular file immediately before unlink; no link target is followed.
        with self.scope.lock:
            if self.read()['instance_id']!=instance:return False
            self.scope.unlink('instance.json')
            return True

    def close(self):self.scope.close()
