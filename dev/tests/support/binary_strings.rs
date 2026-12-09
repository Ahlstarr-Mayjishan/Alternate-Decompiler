// Generated one-instance binary; no imported source is executed.
pub fn packet(metadata: bool, declared: Option<u32>, name: &[u8], source: &[u8]) -> Vec<u8> {
    fn string(bytes: &[u8], declared: Option<u32>) -> Vec<u8> {
        let mut out = declared
            .unwrap_or(bytes.len() as u32)
            .to_le_bytes()
            .to_vec();
        out.extend(bytes);
        out
    }
    fn chunk(out: &mut Vec<u8>, name: &[u8; 4], body: Vec<u8>) {
        out.extend(name);
        out.extend(0_u32.to_le_bytes());
        out.extend((body.len() as u32).to_le_bytes());
        out.extend(0_u32.to_le_bytes());
        out.extend(body);
    }
    let mut out = b"<roblox!\x89\xff\r\n\x1a\n".to_vec();
    out.extend(0_u16.to_le_bytes());
    out.extend(1_u32.to_le_bytes());
    out.extend(1_u32.to_le_bytes());
    out.extend([0; 8]);
    if metadata {
        let mut body = 1_u32.to_le_bytes().to_vec();
        body.extend(string(b"key", None));
        body.extend(string(b"value", declared));
        chunk(&mut out, b"META", body);
    }
    let mut inst = 0_u32.to_le_bytes().to_vec();
    inst.extend(string(b"ModuleScript", None));
    inst.push(0);
    inst.extend(1_u32.to_le_bytes());
    inst.extend(2_u32.to_be_bytes()); // Zigzag referent 1.
    chunk(&mut out, b"INST", inst);
    for (property, value, length) in [
        (b"Name".as_slice(), name, None),
        (
            b"Source".as_slice(),
            source,
            if metadata { None } else { declared },
        ),
    ] {
        let mut prop = 0_u32.to_le_bytes().to_vec();
        prop.extend(string(property, None));
        prop.push(1);
        prop.extend(string(value, length));
        chunk(&mut out, b"PROP", prop);
    }
    let mut parents = vec![0];
    parents.extend(1_u32.to_le_bytes());
    parents.extend(2_u32.to_be_bytes());
    parents.extend(1_u32.to_be_bytes()); // Parent -1.
    chunk(&mut out, b"PRNT", parents);
    chunk(&mut out, b"END\0", b"</roblox>".to_vec());
    out
}
