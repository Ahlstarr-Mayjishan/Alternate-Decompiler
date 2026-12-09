// One-instance Content property fixture. Source is data and is never executed.
pub fn packet(body: &[u8], mut bytes: Vec<u8>) -> Vec<u8> {
    let mut offset = 32;
    while &bytes[offset..offset + 4] != b"PRNT" {
        let len = u32::from_le_bytes(bytes[offset + 8..offset + 12].try_into().unwrap());
        offset += 16 + len as usize;
    }
    let mut prop = 0_u32.to_le_bytes().to_vec();
    prop.extend(9_u32.to_le_bytes());
    prop.extend(b"QAContent");
    prop.push(0x22);
    prop.extend(body);
    let mut chunk = b"PROP".to_vec();
    chunk.extend(0_u32.to_le_bytes());
    chunk.extend((prop.len() as u32).to_le_bytes());
    chunk.extend(0_u32.to_le_bytes());
    chunk.extend(prop);
    bytes.splice(offset..offset, chunk);
    bytes
}

pub fn body(
    kind: u32,
    uris: &[&str],
    objects: &[i32],
    external: Option<u32>,
    external_bytes: &[u8],
) -> Vec<u8> {
    let mut out = (kind * 2).to_be_bytes().to_vec();
    out.extend((uris.len() as u32).to_le_bytes());
    for uri in uris {
        out.extend((uri.len() as u32).to_le_bytes());
        out.extend(uri.as_bytes());
    }
    out.extend((objects.len() as u32).to_le_bytes());
    let mut previous = 0;
    for object in objects {
        let delta = object - previous;
        previous = *object;
        out.extend(((delta << 1) ^ (delta >> 31)).to_be_bytes());
    }
    if let Some(count) = external {
        out.extend(count.to_le_bytes());
    }
    out.extend(external_bytes);
    out
}

pub fn malformed() -> Vec<Vec<u8>> {
    let mut cases = vec![
        body(0, &[], &[], None, &[]),
        body(1, &[], &[], Some(0), &[]),
        body(2, &[], &[], Some(0), &[]),
        body(0, &[], &[], Some(1), &[]),
    ];
    for offset in [4, 8, 12] {
        let mut bytes = body(0, &[], &[], Some(0), &[]);
        bytes[offset..offset + 4].copy_from_slice(&u32::MAX.to_le_bytes());
        cases.push(bytes);
    }
    cases
}
