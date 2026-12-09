use rbxl_script_extractor::import;
#[test]
fn bss_snapshot_cleanup_groups_detached_and_excludes_session_noise() {
    let temp = Temp::new();
    let input = temp.0.join("bss.ahl");
    let output = temp.0.join("converted");
    let document = serde_json::json!({
        "format":"potassium-ahl", "formatVersion":1, "schemaVersion":2,
        "hierarchyFormat":"potassium-nodes-v2", "placeId":1537690962,
        "nodes":[
            {"id":"rs","name":"ReplicatedStorage","className":"ReplicatedStorage"},
            {"id":"ws","name":"Workspace","className":"Workspace"},
            {"id":"sys","name":"RobloxReplicatedStorage","className":"RobloxReplicatedStorage"},
            {"id":"engine","parentId":"sys","name":"System","className":"RemoteEvent"},
            {"id":"remote","parentId":"rs","name":"Real","className":"RemoteEvent"},
            {"id":"loose","name":"Chick","className":"Script","sourceId":"code"},
            {"id":"npc","parentId":"ws","name":"Onett","className":"Model"},
            {"id":"sound","parentId":"npc","name":"CharacterSoundEvent","className":"RemoteEvent"},
            {"id":"keep","parentId":"rs","name":"CharacterSoundEvent","className":"RemoteEvent"},
            {"id":"avatar","parentId":"ws","name":"SessionUser","className":"Model"},
            {"id":"anim","parentId":"avatar","name":"Animate","className":"LocalScript","sourceId":"code"},
            {"id":"health","parentId":"avatar","name":"Health","className":"Script"},
            {"id":"bag","parentId":"avatar","name":"Red Port-O-Hive","className":"Tool"}
        ], "sources":[{"id":"code","source":"return 42"}]
    });
    let raw = serde_json::to_vec(&document).unwrap();
    fs::write(&input, &raw).unwrap();
    import::convert(&input, &output, "BSS").unwrap();
    let manifest: serde_json::Value =
        serde_json::from_slice(&fs::read(output.join("studio-import-manifest.json")).unwrap())
            .unwrap();
    let nodes = manifest["nodes"].as_array().unwrap();
    for id in ["sys", "engine", "sound", "avatar", "anim", "health", "bag"] {
        assert!(!nodes.iter().any(|node| node["id"] == id));
    }
    for id in ["keep", "remote", "npc", "loose"] {
        assert!(nodes.iter().any(|node| node["id"] == id));
    }
    let loose = nodes.iter().find(|node| node["id"] == "loose").unwrap();
    assert_eq!(loose["parentId"], manifest["snapshotCleanup"]["archiveId"]);
    assert_eq!(
        fs::read(output.join(loose["rojoFile"].as_str().unwrap())).unwrap(),
        b"return 42"
    );
    assert_eq!(fs::read(&input).unwrap(), raw);
    // Other places retain their complete imported inventory.
    let mut other = document;
    other["placeId"] = serde_json::json!(1);
    fs::write(&input, serde_json::to_vec(&other).unwrap()).unwrap();
    assert_eq!(import::read(&input).unwrap().summary.nodes, 13);
}

#[test]
#[ignore = "manual synthetic offline XML performance measurement"]
fn synthetic_deep_xml_read_benchmark() {
    use std::io::Write;
    let temp = Temp::new();
    let input = temp.0.join("synthetic.rbxlx");
    let mut output = std::io::BufWriter::new(fs::File::create(&input).unwrap());
    write!(output, "<roblox version=\"4\">").unwrap();
    for _ in 0..127 {
        write!(
            output,
            "<Item class=\"Folder\"><Properties><string name=\"Name\">Folder</string></Properties>"
        )
        .unwrap();
    }
    for _ in 0..100_000 {
        write!(output, "<Item class=\"RemoteEvent\"><Properties><string name=\"Name\">Signal</string></Properties></Item>").unwrap();
    }
    for _ in 0..127 {
        write!(output, "</Item>").unwrap();
    }
    write!(output, "</roblox>").unwrap();
    output.flush().unwrap();
    drop(output);
    let mut times = Vec::new();
    for _ in 0..3 {
        let start = std::time::Instant::now();
        let result = import::read(&input).unwrap();
        times.push(start.elapsed().as_millis());
        assert_eq!(result.summary.nodes, 100_127);
        assert_eq!(result.summary.classes["RemoteEvent"], 100_000);
        assert_eq!(result.summary.missing_sources, 0);
    }
    println!(
        "synthetic_deep_xml bytes={} nodes=100127 depth=128 read_ms={times:?}",
        fs::metadata(&input).unwrap().len()
    );
}
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
};
struct Temp(PathBuf);
impl Temp {
    fn new() -> Self {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let p = std::env::temp_dir().join(format!(
            "potassium-readers-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&p).unwrap();
        Self(p)
    }
}
impl Drop for Temp {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
#[test]
fn binary_places_and_models_match_xml_inventory() {
    let fixture = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/hierarchy.rbxlx");
    let wanted = import::read(&fixture).unwrap().summary;
    let dom = rbx_xml::from_reader_default(fs::File::open(&fixture).unwrap()).unwrap();
    let temp = Temp::new();
    fn sources(output: &std::path::Path) -> Vec<(String, String, Vec<u8>)> {
        let manifest: serde_json::Value =
            serde_json::from_slice(&fs::read(output.join("studio-import-manifest.json")).unwrap())
                .unwrap();
        let mut inventory: Vec<_> = manifest["nodes"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|node| {
                node["rojoFile"].as_str().map(|path| {
                    (
                        node["className"].as_str().unwrap().to_owned(),
                        node["name"].as_str().unwrap().to_owned(),
                        fs::read(output.join(path)).unwrap(),
                    )
                })
            })
            .collect();
        inventory.sort();
        inventory
    }
    let xml_output = temp.0.join("xml-reference");
    import::convert(&fixture, &xml_output, "XML reference").unwrap();
    let expected_sources = sources(&xml_output);
    assert!(!expected_sources.is_empty());
    for (compression_index, compression) in [
        rbx_binary::CompressionType::None,
        rbx_binary::CompressionType::Lz4,
        rbx_binary::CompressionType::Zstd,
    ]
    .into_iter()
    .enumerate()
    {
        for extension in ["rbxl", "rbxm", "rbxlx", "rbxmx"] {
            let path = temp.0.join(format!("place.{extension}"));
            rbx_binary::Serializer::new()
                .compression_type(compression)
                .serialize(
                    fs::File::create(&path).unwrap(),
                    &dom,
                    dom.root().children(),
                )
                .unwrap();
            let actual = import::read(&path).unwrap().summary;
            assert_eq!(actual.classes, wanted.classes);
            assert_eq!(actual.nodes, wanted.nodes);
            assert_eq!(actual.missing_sources, 0);
            let output = temp
                .0
                .join(format!("binary-out-{compression_index}-{extension}"));
            import::convert(&path, &output, "Binary source QA").unwrap();
            assert_eq!(
                sources(&output),
                expected_sources,
                "Binary codec changed source content"
            );
        }
    }
    let model = temp.0.join("model.RBXMX");
    fs::copy(fixture, &model).unwrap();
    assert_eq!(
        import::read(&model).unwrap().summary.classes,
        wanted.classes
    );
}
#[test]
fn xml_with_binary_extension_preserves_hierarchy_and_source() {
    let temp = Temp::new();
    let xml = "\u{feff}<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<roblox version=\"4\"><Item class=\"ModuleScript\"><Properties><string name=\"Name\">Mẹ</string><ProtectedString name=\"Source\">return 'α'</ProtectedString></Properties><Item class=\"LocalScript\"><Properties><string name=\"Name\">Con</string><ProtectedString name=\"Source\">print('child')</ProtectedString></Properties></Item></Item></roblox>";
    for extension in ["rbxl", "RBXM"] {
        let input = temp.0.join(format!("xml.{extension}"));
        fs::write(&input, xml).unwrap();
        let parsed = import::read(&input).unwrap();
        assert_eq!(parsed.nodes.len(), 2);
        assert_eq!(parsed.nodes[0].name, "Mẹ");
        assert_eq!(
            parsed.nodes[1].parent_id.as_ref(),
            Some(&parsed.nodes[0].id)
        );
        let out = temp.0.join(format!("output-{extension}"));
        import::convert(&input, &out, "Test").unwrap();
        assert_eq!(
            fs::read_to_string(out.join("src/n0/b/init.luau")).unwrap(),
            "return 'α'"
        );
        assert_eq!(
            fs::read_to_string(out.join("src/n0/b/n1/b/init.client.luau")).unwrap(),
            "print('child')"
        );
        assert_eq!(fs::read_to_string(input).unwrap(), xml);
    }
}
#[test]
fn malformed_xml_never_creates_an_output() {
    let temp = Temp::new();
    let input = temp.0.join("bad.rbxlx");
    fs::write(&input, b"<roblox version=\"4\"><Item>").unwrap();
    let output = temp.0.join("out");
    assert!(import::convert(&input, &output, "bad").is_err());
    assert!(!output.exists());
}

#[test]
fn v2_manifest_preserves_script_execution_properties_and_sources() {
    let temp = Temp::new();
    fs::write(temp.0.join("source.luau"), "-- Never execute QA source").unwrap();
    let input = temp.0.join("manifest.json");
    let packet = serde_json::json!({"schemaVersion":2,"hierarchyFormat":"potassium-nodes-v2","placeId":123,
    "nodes":[
        {"id":"s","name":"Client","className":"Script","sourceFile":"source.luau","properties":{"Disabled":true,"RunContext":"Client"}},
        {"id":"l","parentId":"s","name":"Child","className":"LocalScript","properties":{"Disabled":false}}
    ]});
    fs::write(&input, serde_json::to_vec(&packet).unwrap()).unwrap();
    rbxl_script_extractor::inspect(&input).unwrap();
    let output = temp.0.join("out");
    rbxl_script_extractor::convert(&input, &output, "Property QA").unwrap();
    let project: serde_json::Value =
        serde_json::from_slice(&fs::read(output.join("src/n0/default.project.json")).unwrap())
            .unwrap();
    assert_eq!(project["tree"]["$properties"]["Disabled"], true);
    assert_eq!(project["tree"]["$properties"]["RunContext"], "Client");
    let child: serde_json::Value =
        serde_json::from_slice(&fs::read(output.join("src/n0/b/n1/default.project.json")).unwrap())
            .unwrap();
    assert_eq!(child["tree"]["$properties"]["Disabled"], false);
    assert_eq!(
        fs::read_to_string(output.join("src/n0/b/init.server.luau")).unwrap(),
        "-- Never execute QA source"
    );
}

#[test]
fn v2_manifest_rejects_invalid_execution_properties_before_output() {
    let temp = Temp::new();
    let input = temp.0.join("manifest.json");
    for (class, properties) in [
        ("Script", serde_json::json!({"Disabled":"true"})),
        ("Script", serde_json::json!({"RunContext":"Unknown"})),
        ("LocalScript", serde_json::json!({"RunContext":"Client"})),
        ("ModuleScript", serde_json::json!({"Disabled":true})),
        ("Script", serde_json::json!({"Unexpected":1})),
        ("Script", serde_json::Value::Null),
    ] {
        let packet = serde_json::json!({"schemaVersion":2,"hierarchyFormat":"potassium-nodes-v2","placeId":123,
            "nodes":[{"id":"s","name":"QA","className":class,"properties":properties}]});
        fs::write(&input, serde_json::to_vec(&packet).unwrap()).unwrap();
        assert!(
            rbxl_script_extractor::inspect(&input).is_err(),
            "Invalid properties accepted in preview: {properties}"
        );
        let output = temp.0.join("out");
        assert!(rbxl_script_extractor::convert(&input, &output, "Property QA").is_err());
        assert!(!output.exists());
    }
}

#[test]
fn oversized_manifest_is_rejected_before_parsing_or_output() {
    let temp = Temp::new();
    let input = temp.0.join("manifest.json");
    fs::File::create(&input)
        .unwrap()
        .set_len(512 * 1024 * 1024 + 1)
        .unwrap();
    for result in [
        rbxl_script_extractor::inspect(&input).map(|_| ()),
        rbxl_script_extractor::convert(&input, &temp.0.join("out"), "QA"),
    ] {
        assert!(result.err().unwrap().to_string().contains("512 MiB limit"));
    }
    assert!(!temp.0.join("out").exists());
}

#[test]
fn oversized_external_source_is_rejected_in_preview_and_conversion() {
    let temp = Temp::new();
    fs::File::create(temp.0.join("source.luau"))
        .unwrap()
        .set_len(512 * 1024 * 1024 + 1)
        .unwrap();
    let input = temp.0.join("manifest.json");
    let packet = serde_json::json!({"schemaVersion":2,"hierarchyFormat":"potassium-nodes-v2","placeId":1,
        "nodes":[{"id":"s","name":"QA","className":"Script","sourceFile":"source.luau"}]});
    fs::write(&input, serde_json::to_vec(&packet).unwrap()).unwrap();
    for result in [
        rbxl_script_extractor::inspect(&input).map(|_| ()),
        rbxl_script_extractor::convert(&input, &temp.0.join("out"), "QA"),
    ] {
        assert!(result.err().unwrap().to_string().contains("512 MiB limit"));
    }
    assert!(!temp.0.join("out").exists());
}

#[test]
fn engine_remote_container_is_archived_without_changing_input_identity_or_lookalikes() {
    let temp = Temp::new();
    let xml = "<roblox version=\"4\"><Item class=\"RobloxReplicatedStorage\"><Properties><string name=\"Name\">RobloxReplicatedStorage</string></Properties><Item class=\"RemoteEvent\"><Properties><string name=\"Name\">Same</string></Properties></Item><Item class=\"RemoteFunction\"><Properties><string name=\"Name\">Same</string></Properties></Item><Item class=\"ModuleScript\"><Properties><string name=\"Name\">Code</string><ProtectedString name=\"Source\">return 42</ProtectedString></Properties><Item class=\"UnreliableRemoteEvent\"/></Item></Item><Item class=\"Folder\"><Properties><string name=\"Name\">RobloxReplicatedStorage</string></Properties><Item class=\"RemoteEvent\"/></Item></roblox>";
    let input = temp.0.join("native.rbxlx");
    let xml = xml.replace("</roblox>", "<Item class=\"Player\"><Properties><string name=\"Name\">QA Player</string></Properties><Item class=\"PlayerGui\"><Properties><string name=\"Name\">PlayerGui</string></Properties><Item class=\"LocalScript\"><Properties><ProtectedString name=\"Source\">print('client')</ProtectedString></Properties></Item></Item></Item></roblox>");
    fs::write(&input, &xml).unwrap();
    let dom = rbx_xml::from_reader_default(xml.as_bytes()).unwrap();
    for extension in ["rbxlx", "rbxl"] {
        let file = temp.0.join(format!("native.{extension}"));
        if extension == "rbxl" {
            rbx_binary::to_writer(
                fs::File::create(&file).unwrap(),
                &dom,
                dom.root().children(),
            )
            .unwrap();
        }
        let output = temp.0.join(format!("out-{extension}"));
        let summary = import::convert(&file, &output, "Native").unwrap();
        assert!(summary.contains("editable archives"));
        let manifest: serde_json::Value =
            serde_json::from_slice(&fs::read(output.join("studio-import-manifest.json")).unwrap())
                .unwrap();
        let nodes = manifest["nodes"].as_array().unwrap();
        assert_eq!(nodes.len(), 10);
        assert_eq!(nodes[0]["className"], "RobloxReplicatedStorage");
        assert_eq!(nodes[0]["studioClassName"], "Folder");
        assert_eq!(nodes[1]["parentId"], nodes[0]["id"]);
        assert_eq!(nodes[2]["parentId"], nodes[0]["id"]);
        assert_eq!(nodes[4]["parentId"], nodes[3]["id"]);
        assert_eq!(nodes[5]["className"], "Folder");
        assert!(nodes[5].get("studioClassName").is_none());
        assert_eq!(manifest["studioCompatibility"].as_array().unwrap().len(), 3);
        assert_eq!(nodes[7]["className"], "Player");
        assert_eq!(nodes[8]["className"], "PlayerGui");
        assert_eq!(nodes[7]["studioClassName"], "Folder");
        assert_eq!(nodes[8]["studioClassName"], "Folder");
        assert_eq!(nodes[9]["parentId"], nodes[8]["id"]);
        let project: serde_json::Value =
            serde_json::from_slice(&fs::read(output.join("src/n0/default.project.json")).unwrap())
                .unwrap();
        assert_eq!(project["tree"]["$className"], "Folder");
        assert_eq!(
            project["tree"]["$attributes"]["PotassiumOriginalClass"],
            "RobloxReplicatedStorage"
        );
        assert_eq!(
            project["tree"]["$attributes"]["PotassiumStudioArchive"],
            true
        );
        assert_eq!(
            fs::read_to_string(output.join("src/n0/b/n3/b/init.luau")).unwrap(),
            "return 42"
        );
    }
    assert_eq!(fs::read_to_string(input).unwrap(), xml);
}

#[test]
fn ahl_and_v2_manifest_preserve_runtime_gui_sources_and_failure_metadata() {
    let temp = Temp::new();
    let nodes = serde_json::json!([
        {"id":"p","name":"Player","className":"Player"},
        {"id":"g","parentId":"p","name":"PlayerGui","className":"PlayerGui"},
        {"id":"s","parentId":"g","name":"Client","className":"LocalScript","sourceId":"code"},
        {"id":"failed","parentId":"s","name":"Missing","className":"ModuleScript","status":"failed","error":"Empty bytecode"},
        {"id":"r","parentId":"failed","name":"Signal","className":"RemoteEvent"}
    ]);
    fs::write(temp.0.join("source.luau"), "print('client')").unwrap();
    for extension in ["ahl", "json"] {
        let mut packet = serde_json::json!({"schemaVersion":2,"hierarchyFormat":"potassium-nodes-v2","placeId":123,"nodes":nodes});
        if extension == "ahl" {
            packet["format"] = serde_json::json!("potassium-ahl");
            packet["formatVersion"] = serde_json::json!(1);
            packet["sources"] = serde_json::json!([{"id":"code","source":"print('client')"}]);
        } else {
            packet["nodes"][2]
                .as_object_mut()
                .unwrap()
                .remove("sourceId");
            packet["nodes"][2]["sourceFile"] = serde_json::json!("source.luau");
        }
        let input = temp.0.join(format!("input.{extension}"));
        fs::write(&input, serde_json::to_vec(&packet).unwrap()).unwrap();
        let output = temp.0.join(format!("out-{extension}"));
        rbxl_script_extractor::convert(&input, &output, "GUI archive").unwrap();
        let manifest: serde_json::Value =
            serde_json::from_slice(&fs::read(output.join("studio-import-manifest.json")).unwrap())
                .unwrap();
        assert_eq!(manifest["studioCompatibility"].as_array().unwrap().len(), 2);
        assert_eq!(manifest["nodes"][0]["studioClassName"], "Folder");
        assert_eq!(manifest["nodes"][1]["studioClassName"], "Folder");
        assert_eq!(manifest["nodes"][3]["error"], "Empty bytecode");
        assert_eq!(manifest["nodes"][4]["parentId"], "failed");
        let source = manifest["nodes"][2]["rojoFile"].as_str().unwrap();
        assert_eq!(
            fs::read_to_string(output.join(source)).unwrap(),
            "print('client')"
        );
    }
}

#[test]
fn opaque_scene_classes_are_discarded_only_without_retained_descendants() {
    let temp = Temp::new();
    let input = temp.0.join("native.rbxlx");
    fs::write(&input, "<roblox version=\"4\"><Item class=\"\" referent=\"opaque\"><Item class=\"Part\"/></Item><Item class=\"ModuleScript\"><Properties><ProtectedString name=\"Source\">return 42</ProtectedString></Properties></Item></roblox>").unwrap();
    assert_eq!(import::read(&input).unwrap().nodes.len(), 1);
    for class in ["", " class=\"\""] {
        fs::write(
            &input,
            format!(
                "<roblox version=\"4\"><Item{class}><Item class=\"RemoteEvent\"/></Item></roblox>"
            ),
        )
        .unwrap();
        let output = temp.0.join("unsafe");
        assert!(import::convert(&input, &output, "Unsafe").is_err());
        assert!(!output.exists());
    }
}

#[test]
fn streaming_reader_ignores_scene_values_and_preserves_text_and_sibling_order() {
    let temp = Temp::new();
    let input = temp.0.join("stream.rbxlx");
    fs::write(&input, "<roblox version=\"4\"><Item class=\"Folder\"><Properties><string name=\"Name\">Mẹ &amp; con</string><token name=\"Unused\"></token><NewSceneType name=\"Unused2\"/></Properties><Item class=\"Part\"><Properties><string name=\"Name\">Ignored</string></Properties></Item><Item class=\"Script\"><Properties><string name=\"Name\">A</string><ProtectedString name=\"Source\">  &lt;![CDATA[<![CDATA[x\r\ny]]>&#10;&#x3b1;&amp;  </ProtectedString><token name=\"RunContext\">2</token><bool name=\"Disabled\">true</bool></Properties><Item class=\"RemoteEvent\"/></Item><Item class=\"ModuleScript\"><Properties><string name=\"Name\">B</string><string name=\"Source\"></string></Properties></Item></Item></roblox>").unwrap();
    let imported = import::read(&input).unwrap();
    assert_eq!(
        imported
            .nodes
            .iter()
            .map(|n| n.name.as_str())
            .collect::<Vec<_>>(),
        ["Mẹ & con", "A", "RemoteEvent", "B"]
    );
    assert_eq!(imported.summary.missing_sources, 0);
    let out = temp.0.join("out");
    import::convert(&input, &out, "Test").unwrap();
    assert_eq!(
        fs::read_to_string(out.join("src/n0/b/n1/b/init.server.luau")).unwrap(),
        "  <![CDATA[x\ny\nα&  "
    );
    let project = fs::read_to_string(out.join("src/n0/b/n1/default.project.json")).unwrap();
    assert!(project.contains("\"Client\""));
    assert!(project.contains("\"Disabled\": true"));
    assert_eq!(
        fs::metadata(out.join("src/n0/b/n3/b/init.luau"))
            .unwrap()
            .len(),
        0
    );
}

#[test]
fn streaming_reader_rejects_invalid_relevant_fields_and_document_structure() {
    let temp = Temp::new();
    let input = temp.0.join("invalid.rbxlx");
    for xml in [
        "<roblox version=\"4\"/><roblox version=\"4\"/>",
        "<roblox version=\"4\"><Item class=\"Script\"><Properties><token name=\"RunContext\"/></Properties></Item></roblox>",
        "<roblox version=\"4\"><Item class=\"Script\"><Properties><bool name=\"Disabled\">maybe</bool></Properties></Item></roblox>",
        "<roblox version=\"4\"><Item class=\"Script\"><Properties><string name=\"Name\">A</string><string name=\"Name\">B</string></Properties></Item></roblox>",
        "<roblox version=\"4\"><Item class=\"Script\"><Properties><ProtectedString name=\"Source\">&unknown;</ProtectedString></Properties></Item></roblox>",
        "<roblox version=\"4\"><Item class=\"Script\"><Properties><ProtectedString name=\"Source\"><Item class=\"Folder\"/></ProtectedString></Properties></Item></roblox>",
        "<roblox version=\"4\"><Item class=\"Script\"></Wrong></roblox>",
    ] {
        fs::write(&input, xml).unwrap();
        assert!(
            import::read(&input).is_err(),
            "Accepted malformed input: {xml}"
        );
    }
}

#[test]
fn truncated_binary_is_a_recoverable_error_before_output_for_every_supported_extension() {
    let temp = Temp::new();
    for (compressed, decoded, body) in [
        (1_u32, 4_u32, vec![0]),
        (0, 8, vec![0; 4]),
        (8, 4, vec![0; 4]),
    ] {
        let mut packet = b"<roblox!\x89\xff\r\n\x1a\n".to_vec();
        packet.extend([0; 18]);
        packet.extend(b"META");
        packet.extend(compressed.to_le_bytes());
        packet.extend(decoded.to_le_bytes());
        packet.extend([0; 4]);
        packet.extend(body);
        for extension in ["rbxl", "rbxm", "rbxlx", "rbxmx"] {
            let input = temp.0.join(format!("partial.{extension}"));
            fs::write(&input, &packet).unwrap();
            let result = std::panic::catch_unwind(|| import::read(&input));
            assert!(
                result.is_ok(),
                "Malformed binary panicked instead of reporting an error"
            );
            assert!(result.unwrap().is_err());
            let output = temp.0.join("out");
            let result = std::panic::catch_unwind(|| import::convert(&input, &output, "QA"));
            assert!(
                result.is_ok(),
                "Malformed conversion panicked instead of reporting an error"
            );
            assert!(result.unwrap().is_err());
            assert!(!output.exists());
        }
    }
    assert!(!fs::read_dir(&temp.0).unwrap().any(|p| {
        p.unwrap()
            .file_name()
            .to_string_lossy()
            .starts_with(".potassium-stage-")
    }));
}

#[test]
fn decoded_length_mismatch_is_a_recoverable_error_for_lz4_and_zstd() {
    let temp = Temp::new();
    // Complete blocks encoding four zero bytes; outer chunk claims eight.
    for body in [
        vec![0x40, 0, 0, 0, 0],
        vec![0x28, 0xb5, 0x2f, 0xfd, 0x20, 4, 0x21, 0, 0, 0, 0, 0, 0],
    ] {
        let mut packet = b"<roblox!\x89\xff\r\n\x1a\n".to_vec();
        packet.extend([0; 18]);
        packet.extend(b"META");
        packet.extend((body.len() as u32).to_le_bytes());
        packet.extend(8_u32.to_le_bytes());
        packet.extend([0; 4]);
        packet.extend(body);
        for extension in ["rbxl", "rbxm", "rbxlx", "rbxmx"] {
            let input = temp.0.join(format!("mismatch.{extension}"));
            fs::write(&input, &packet).unwrap();
            let result = std::panic::catch_unwind(|| import::read(&input));
            assert!(
                result.is_ok(),
                "Complete compressed chunk panicked instead of returning a decoded length error"
            );
            assert!(
                result
                    .unwrap()
                    .err()
                    .unwrap()
                    .to_string()
                    .contains("decoded length")
            );
            let output = temp.0.join("out");
            let result = std::panic::catch_unwind(|| import::convert(&input, &output, "QA"));
            assert!(
                result.is_ok(),
                "Compressed conversion panicked instead of reporting an error"
            );
            assert!(result.unwrap().is_err());
            assert!(!output.exists());
        }
    }
    assert!(!fs::read_dir(&temp.0).unwrap().any(|entry| {
        entry
            .unwrap()
            .file_name()
            .to_string_lossy()
            .starts_with(".potassium-stage-")
    }));
}

#[path = "support/binary_strings.rs"]
mod binary_strings;

#[test]
fn truncated_internal_strings_are_rejected_before_publishing_output() {
    let temp = Temp::new();
    for declared in [80, u32::MAX] {
        for metadata in [false, true] {
            for extension in ["rbxl", "rbxm", "rbxlx", "rbxmx"] {
                let input = temp.0.join(format!("string.{extension}"));
                fs::write(
                    &input,
                    binary_strings::packet(metadata, Some(declared), b"QA", b"return 42"),
                )
                .unwrap();
                let result = import::read(&input);
                assert!(
                    result.is_err(),
                    "Accepted incomplete internal string: metadata={metadata}"
                );
                assert!(result.err().unwrap().to_string().contains("truncated"));
                let output = temp.0.join("out");
                assert!(import::convert(&input, &output, "QA").is_err());
                assert!(!output.exists());
            }
        }
    }
    assert!(!fs::read_dir(&temp.0).unwrap().any(|entry| {
        entry
            .unwrap()
            .file_name()
            .to_string_lossy()
            .starts_with(".potassium-stage-")
    }));
}

#[test]
fn exact_internal_strings_preserve_empty_and_unicode_sources() {
    let temp = Temp::new();
    for (index, source) in ["", "return 'Mẹ và con α'\r\n"].into_iter().enumerate() {
        let input = temp.0.join("exact.rbxl");
        fs::write(
            &input,
            binary_strings::packet(true, None, "Tên α".as_bytes(), source.as_bytes()),
        )
        .unwrap();
        let output = temp.0.join(format!("out-{index}"));
        import::convert(&input, &output, "QA").unwrap();
        let manifest: serde_json::Value =
            serde_json::from_slice(&fs::read(output.join("studio-import-manifest.json")).unwrap())
                .unwrap();
        let node = &manifest["nodes"][0];
        assert_eq!(node["name"], "Tên α");
        assert_eq!(
            fs::read(output.join(node["rojoFile"].as_str().unwrap())).unwrap(),
            source.as_bytes()
        );
    }
}

#[path = "support/binary_content.rs"]
mod binary_content;

#[test]
fn incomplete_content_tables_are_errors_without_panic_or_output() {
    let temp = Temp::new();
    for (index, body) in binary_content::malformed().into_iter().enumerate() {
        for extension in ["rbxl", "rbxm", "rbxlx", "rbxmx"] {
            let input = temp.0.join(format!("content-{index}.{extension}"));
            fs::write(
                &input,
                binary_content::packet(
                    &body,
                    binary_strings::packet(false, None, b"Content QA", b"return 42"),
                ),
            )
            .unwrap();
            let result = std::panic::catch_unwind(|| import::read(&input));
            assert!(result.is_ok(), "Content table {index} caused a panic");
            assert!(
                result.unwrap().is_err(),
                "Incomplete Content table {index} accepted"
            );
            let output = temp.0.join(format!("out-{index}-{extension}"));
            let result = std::panic::catch_unwind(|| import::convert(&input, &output, "QA"));
            assert!(result.is_ok(), "Content conversion {index} caused a panic");
            assert!(result.unwrap().is_err());
            assert!(!output.exists());
        }
    }
    assert!(!fs::read_dir(&temp.0).unwrap().any(|entry| {
        entry
            .unwrap()
            .file_name()
            .to_string_lossy()
            .starts_with(".potassium-stage-")
    }));
}

#[test]
fn valid_content_tables_keep_none_uri_object_and_script_source() {
    use rbx_dom_weak::types::{ContentType, Variant};
    let temp = Temp::new();
    for (index, body) in [
        binary_content::body(0, &[], &[], Some(0), &[]),
        binary_content::body(1, &["rbxasset://Mẹ α"], &[], Some(0), &[]),
        binary_content::body(2, &[], &[1], Some(0), &[]),
        binary_content::body(0, &[], &[], Some(1), &42_i32.to_be_bytes()),
    ]
    .into_iter()
    .enumerate()
    {
        let packet = binary_content::packet(
            &body,
            binary_strings::packet(false, None, b"Content QA", b"return 42"),
        );
        let dom = rbx_binary::from_reader(packet.as_slice()).unwrap();
        let instance = dom.get_by_ref(dom.root().children()[0]).unwrap();
        let Variant::Content(content) = &instance.properties[&"QAContent".into()] else {
            panic!("Content variant changed")
        };
        match index {
            0 | 3 => assert!(matches!(content.value(), ContentType::None)),
            1 => assert!(
                matches!(content.value(), ContentType::Uri(uri) if uri == "rbxasset://Mẹ α")
            ),
            2 => assert!(
                matches!(content.value(), ContentType::Object(referent) if *referent == instance.referent())
            ),
            _ => unreachable!(),
        }
        for extension in ["rbxl", "rbxm", "rbxlx", "rbxmx"] {
            let input = temp.0.join(format!("valid-{index}.{extension}"));
            fs::write(&input, &packet).unwrap();
            assert_eq!(import::read(&input).unwrap().summary.nodes, 1);
            let output = temp.0.join(format!("valid-out-{index}-{extension}"));
            import::convert(&input, &output, "QA").unwrap();
            let manifest: serde_json::Value = serde_json::from_slice(
                &fs::read(output.join("studio-import-manifest.json")).unwrap(),
            )
            .unwrap();
            let node = &manifest["nodes"][0];
            assert_eq!(node["name"], "Content QA");
            assert_eq!(
                fs::read(output.join(node["rojoFile"].as_str().unwrap())).unwrap(),
                b"return 42"
            );
        }
    }
}

#[path = "support/binary_parents.rs"]
mod binary_parents;

#[test]
fn malformed_binary_parent_graphs_are_rejected_before_output() {
    let temp = Temp::new();
    for (index, packet) in binary_parents::malformed().into_iter().enumerate() {
        for extension in ["rbxl", "rbxm", "rbxlx", "rbxmx"] {
            let input = temp.0.join(format!("parent-{index}.{extension}"));
            fs::write(&input, &packet).unwrap();
            let result = std::panic::catch_unwind(|| import::read(&input));
            assert!(result.is_ok(), "Parent graph {index} panicked");
            assert!(
                result.unwrap().is_err(),
                "Invalid parent graph {index} accepted"
            );
            let output = temp.0.join(format!("out-{index}-{extension}"));
            let result = std::panic::catch_unwind(|| import::convert(&input, &output, "QA"));
            assert!(result.is_ok(), "Parent graph conversion {index} panicked");
            assert!(result.unwrap().is_err());
            assert!(!output.exists());
        }
    }
    assert!(!fs::read_dir(&temp.0).unwrap().any(|entry| {
        entry
            .unwrap()
            .file_name()
            .to_string_lossy()
            .starts_with(".potassium-stage-")
    }));
}

#[test]
fn valid_binary_parent_graphs_keep_order_duplicates_unicode_and_source() {
    use rbx_dom_weak::types::Variant;
    let temp = Temp::new();
    for (index, tables) in [
        vec![(&[4, 3, 2, 1][..], &[2, 1, 1, -1][..])],
        vec![(&[4, 3][..], &[2, 1][..]), (&[2, 1][..], &[1, -1][..])],
    ]
    .into_iter()
    .enumerate()
    {
        let packet = binary_parents::packet(4, &tables);
        let dom = rbx_binary::from_reader(packet.as_slice()).unwrap();
        let root = dom.get_by_ref(dom.root().children()[0]).unwrap();
        assert_eq!(root.name, "母 α");
        assert_eq!(root.children().len(), 2);
        for (referent, source_index) in root.children().iter().zip([2, 1]) {
            let child = dom.get_by_ref(*referent).unwrap();
            assert_eq!(child.name, "Same");
            assert_eq!(
                &child.properties[&"Source".into()],
                &Variant::String(binary_parents::source(source_index))
            );
            assert_eq!(child.children().len(), usize::from(source_index == 1));
        }
        for extension in ["rbxl", "rbxm", "rbxlx", "rbxmx"] {
            let input = temp.0.join(format!("valid-{index}.{extension}"));
            fs::write(&input, &packet).unwrap();
            assert_eq!(import::read(&input).unwrap().summary.nodes, 4);
            let output = temp.0.join(format!("valid-out-{index}-{extension}"));
            import::convert(&input, &output, "QA").unwrap();
            let manifest: serde_json::Value = serde_json::from_slice(
                &fs::read(output.join("studio-import-manifest.json")).unwrap(),
            )
            .unwrap();
            let nodes = manifest["nodes"].as_array().unwrap();
            let by_id: std::collections::HashMap<_, _> = nodes
                .iter()
                .map(|node| {
                    let bytes = fs::read(output.join(node["rojoFile"].as_str().unwrap())).unwrap();
                    let i = (0..4)
                        .find(|i| bytes == binary_parents::source(*i).as_bytes())
                        .unwrap();
                    assert_eq!(node["name"], ["母 α", "Same", "Same", "Child"][i]);
                    (node["id"].as_str().unwrap(), i)
                })
                .collect();
            assert_eq!(by_id.len(), 4);
            for node in nodes {
                let i = by_id[node["id"].as_str().unwrap()];
                let parent = node
                    .get("parentId")
                    .and_then(|v| v.as_str())
                    .map(|id| by_id[id]);
                assert_eq!(parent, [None, Some(0), Some(0), Some(1)][i]);
            }
        }
    }
    let empty = binary_parents::packet(0, &[(&[], &[])]);
    assert!(
        rbx_binary::from_reader(empty.as_slice())
            .unwrap()
            .root()
            .children()
            .is_empty()
    );
}
