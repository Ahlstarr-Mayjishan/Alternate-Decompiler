"""Controlled tiny binary parent tables. Source is data and is never executed."""
import struct

def word(n): return struct.pack('<I', n)
def string(v): return word(len(v))+v
def chunk(n,b): return struct.pack('<4sIII',n,0,len(b),0)+b
def refs(values):
    last=0;encoded=[]
    for value in values:
        delta=value-last;last=value
        encoded.append(struct.pack('>I',((delta<<1)^(delta>>31))&0xffffffff))
    return bytes(v[i] for i in range(4) for v in encoded)
def packet(count, tables):
    header=b'<roblox!\x89\xff\r\n\x1a\n'+struct.pack('<HII8s',0,1 if count else 0,count,bytes(8))
    if count:
        header+=chunk(b'INST',word(0)+string(b'ModuleScript')+b'\0'+word(count)+refs(range(1,count+1)))
        header+=chunk(b'PROP',word(0)+string(b'Name')+b'\x01'+b''.join(string(f'QA {i}'.encode()) for i in range(count)))
        header+=chunk(b'PROP',word(0)+string(b'Source')+b'\x01'+b''.join(string(f'-- Controlled parent QA {i}\n'.encode()) for i in range(count)))
    for subjects,parents in tables:
        assert len(subjects)==len(parents)
        header+=chunk(b'PRNT',b'\0'+word(len(subjects))+refs(subjects)+refs(parents))
    return header+chunk(b'END\0',b'</roblox>')
CASES={
    'unknown-parent':packet(1,[([1],[2])]),
    'unknown-subject':packet(1,[([2],[-1])]),
    'duplicate-root':packet(1,[([1,1],[-1,-1])]),
    'duplicate-across-chunks':packet(1,[([1],[-1]),([1],[-1])]),
    'root-also-child':packet(1,[([1],[-1]),([1],[1])]),
    'self-cycle':packet(1,[([1],[1])]),
    'two-cycle':packet(2,[([1,2],[2,1])]),
    'partial-cycle':packet(3,[([1,2,3],[-1,3,2])]),
    'missing-parent-entry':packet(2,[([1],[-1])]),
    'missing-parent-table':packet(1,[]),
}

for case, count in [('truncated-arrays',1),('max-parent-count',0xffffffff)]:
    base=packet(1,[])
    CASES[case]=base[:-25]+chunk(b'PRNT',b'\0'+word(count))+base[-25:]
