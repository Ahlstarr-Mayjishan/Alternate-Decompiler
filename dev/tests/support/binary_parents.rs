// Controlled parent graphs. Source is data and is never executed.
pub fn source(index: usize) -> String {
    format!("-- Controlled parent QA {index}\r\n-- Mẹ α\n")
}
pub fn packet(count: usize, tables: &[(&[i32], &[i32])]) -> Vec<u8> {
    fn string(bytes: &[u8]) -> Vec<u8> {
        let mut out = (bytes.len() as u32).to_le_bytes().to_vec();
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
    fn refs(values: &[i32]) -> Vec<u8> {
        let mut last = 0;
        let words: Vec<_> = values
            .iter()
            .map(|value| {
                let delta = value - last;
                last = *value;
                ((delta << 1) ^ (delta >> 31)).to_be_bytes()
            })
            .collect();
        let mut out = Vec::new();
        for i in 0..4 {
            out.extend(words.iter().map(|word| word[i]));
        }
        out
    }
    let mut out = b"<roblox!\x89\xff\r\n\x1a\n".to_vec();
    out.extend(0_u16.to_le_bytes());
    out.extend(u32::from(count != 0).to_le_bytes());
    out.extend((count as u32).to_le_bytes());
    out.extend([0; 8]);
    if count != 0 {
        let mut inst = 0_u32.to_le_bytes().to_vec();
        inst.extend(string(b"ModuleScript"));
        inst.push(0);
        inst.extend((count as u32).to_le_bytes());
        inst.extend(refs(&(1..=count as i32).collect::<Vec<_>>()));
        chunk(&mut out, b"INST", inst);
        for property in ["Name", "Source"] {
            let mut body = 0_u32.to_le_bytes().to_vec();
            body.extend(string(property.as_bytes()));
            body.push(1);
            for i in 0..count {
                let value = if property == "Name" {
                    ["母 α", "Same", "Same", "Child"][i.min(3)].to_string()
                } else {
                    source(i)
                };
                body.extend(string(value.as_bytes()));
            }
            chunk(&mut out, b"PROP", body);
        }
    }
    for (subjects, parents) in tables {
        assert_eq!(subjects.len(), parents.len());
        let mut body = vec![0];
        body.extend((subjects.len() as u32).to_le_bytes());
        body.extend(refs(subjects));
        body.extend(refs(parents));
        chunk(&mut out, b"PRNT", body);
    }
    chunk(&mut out, b"END\0", b"</roblox>".to_vec());
    out
}
pub fn malformed() -> Vec<Vec<u8>> {
    let mut cases = vec![
        packet(1, &[(&[1], &[2])]),
        packet(1, &[(&[2], &[-1])]),
        packet(1, &[(&[1, 1], &[-1, -1])]),
        packet(1, &[(&[1], &[-1]), (&[1], &[-1])]),
        packet(1, &[(&[1], &[-1]), (&[1], &[1])]),
        packet(1, &[(&[1], &[1])]),
        packet(2, &[(&[1, 2], &[2, 1])]),
        packet(3, &[(&[1, 2, 3], &[-1, 3, 2])]),
        packet(2, &[(&[1], &[-1])]),
        packet(1, &[]),
    ];
    for count in [1_u32, u32::MAX] {
        let mut bytes = packet(1, &[]);
        let end = bytes.split_off(bytes.len() - 25);
        let mut body = vec![0];
        body.extend(count.to_le_bytes());
        // A valid count with missing arrays and a false maximal count.
        bytes.extend(b"PRNT");
        bytes.extend(0_u32.to_le_bytes());
        bytes.extend((body.len() as u32).to_le_bytes());
        bytes.extend(0_u32.to_le_bytes());
        bytes.extend(body);
        bytes.extend(end);
        cases.push(bytes);
    }
    cases
}
