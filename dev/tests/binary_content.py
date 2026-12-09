"""Generated one-instance Content tables; Source is never executed."""
import struct
from binary_strings import packet as base_packet, word, string, chunk

def packet(case):
    code={'missing-external-count':0,'missing-uri':1,'missing-object':2,'truncated-external-array':0,'max-uri-count':0,'max-object-count':0,'max-external-count':0}[case]
    body=struct.pack('>I',code*2)+word(0)+word(0)
    if case!='missing-external-count':body+=word(1 if case=='truncated-external-array' else 0)
    if case.startswith('max-'):
        offset={'max-uri-count':4,'max-object-count':8,'max-external-count':12}[case]
        body=body[:offset]+word(0xffffffff)+body[offset+4:]
    data=base_packet('source',malformed=False,name_bytes=b'Content QA')
    offset=32
    while data[offset:offset+4]!=b'PRNT':
        offset+=16+int.from_bytes(data[offset+8:offset+12],'little')
    content=chunk(b'PROP',word(0)+string(b'QAContent')+b'\x22'+body)
    return data[:offset]+content+data[offset:]
