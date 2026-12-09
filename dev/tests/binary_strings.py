"""Small generated binary fixtures; never execute their Source.
"""
import struct

def word(value): return struct.pack('<I',value)
def string(value, length=None): return word(len(value) if length is None else length)+value
def chunk(name, body): return struct.pack('<4sIII',name,0,len(body),0)+body

def packet(case, malformed=True, claim=80, name_bytes=b'QA', source_bytes=b'return 42'):
    header=b'<roblox!\x89\xff\r\n\x1a\n'+struct.pack('<HII8s',0,1,1,bytes(8))
    inst=word(0)+string(b'ModuleScript')+b'\0'+word(1)+struct.pack('>I',2)
    name=word(0)+string(b'Name')+b'\x01'+string(name_bytes)
    source=word(0)+string(b'Source')+b'\x01'+string(source_bytes,claim if malformed and case=='source' else None)
    prnt=b'\0'+word(1)+struct.pack('>II',2,1)
    meta=chunk(b'META',word(1)+string(b'key')+string(b'value',claim if malformed else None)) if case=='metadata' else b''
    return header+meta+chunk(b'INST',inst)+chunk(b'PROP',name)+chunk(b'PROP',source)+chunk(b'PRNT',prnt)+chunk(b'END\0',b'</roblox>')
