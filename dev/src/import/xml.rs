//! Streaming workspace reader: retain script/remote ancestry, not the scene DOM.
use super::{Import, Summary, finish};
use crate::control::CancelToken;
use crate::{Node, Result, is_script};
use quick_xml::{Reader, escape::resolve_predefined_entity, events::Event};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    io::BufReader,
    path::Path,
};

struct Pending {
    node: Node,
    source: Option<String>,
    properties: BTreeMap<String, Value>,
    seen: HashSet<String>,
    has_retained_child: bool,
}
struct Capture {
    depth: usize,
    name: String,
    text: String,
}

pub(super) fn read(path: &Path, cancel: &CancelToken) -> Result<Import> {
    let mut reader = Reader::from_reader(BufReader::with_capacity(
        64 * 1024,
        cancel.open_input(path)?,
    ));
    reader.config_mut().expand_empty_elements = true;
    reader.config_mut().check_comments = true;
    let mut buffer = Vec::with_capacity(4096);
    let mut elements: Vec<String> = Vec::new();
    let mut pending: Vec<Pending> = Vec::new();
    let mut capture: Option<Capture> = None;
    let mut serial = 0_u64;
    let mut root_seen = false;
    let mut result = Import {
        cleanup: Value::Null,
        nodes: Vec::new(),
        summary: Summary::default(),
        sources: HashMap::new(),
        properties: HashMap::new(),
        bytecode_refs: HashMap::new(),
        export_root: None,
        place_id: 0,
        game_context: Value::Null,
    };
    loop {
        cancel.check()?;
        match reader
            .read_event_into(&mut buffer)
            .map_err(|e| format!("XML at byte {}: {e}", reader.error_position()))?
        {
            Event::Start(tag) => {
                let name = tag.name();
                let name = name.as_ref();
                if elements.len() >= 512 {
                    return Err("XML exceeds 512 element levels".into());
                }
                let mut attrs = HashMap::new();
                for attr in tag.attributes() {
                    let attr = attr?;
                    attrs.insert(
                        attr.key.as_ref().to_owned(),
                        attr.normalized_value(quick_xml::XmlVersion::Implicit1_0)?
                            .into_owned(),
                    );
                }
                let parent = elements.last().map(String::as_str);
                if parent.is_none() {
                    if name != "roblox"
                        || root_seen
                        || attrs.get("version").map(String::as_str) != Some("4")
                    {
                        return Err("Expected a single <roblox version=\"4\"> document".into());
                    }
                    root_seen = true;
                }
                if name == "Item" {
                    if !matches!(parent, Some("roblox" | "Item")) {
                        return Err("Item outside Roblox hierarchy".into());
                    }
                    if pending.len() >= 128 {
                        return Err("Hierarchy exceeds 128 levels".into());
                    }
                    // Native place dumps may contain opaque scene objects with
                    // an empty class. Ignore only discarded subtrees; a retained
                    // ancestor must still have a class to preserve its identity.
                    let class = attrs.remove("class").unwrap_or_default();
                    let id = format!("n{serial:06x}");
                    serial += 1;
                    pending.push(Pending {
                        node: Node {
                            id,
                            parent_id: pending.last().map(|p| p.node.id.clone()),
                            name: class.clone(),
                            class_name: class,
                            source_file: None,
                            status: None,
                            error: None,
                        },
                        source: None,
                        properties: BTreeMap::new(),
                        seen: HashSet::new(),
                        has_retained_child: false,
                    });
                } else if name == "Properties" && parent != Some("Item") {
                    return Err("Properties outside Item".into());
                } else if parent == Some("Properties")
                    && let Some(p) = pending.last_mut()
                    && let Some(property) = attrs.get("name")
                {
                    let relevant = match property.as_str() {
                        "Name" => true,
                        "Source" => is_script(&p.node.class_name),
                        "Disabled" => {
                            matches!(p.node.class_name.as_str(), "Script" | "LocalScript")
                        }
                        "RunContext" => p.node.class_name == "Script",
                        _ => false,
                    };
                    if relevant {
                        let valid_type = matches!(
                            (property.as_str(), name),
                            ("Name", "string")
                                | ("Source", "string" | "ProtectedString")
                                | ("Disabled", "bool")
                                | ("RunContext", "token")
                        );
                        if !valid_type || !p.seen.insert(property.clone()) {
                            return Err(format!(
                                "Invalid or duplicate property {}.{property}",
                                p.node.class_name
                            )
                            .into());
                        }
                        capture = Some(Capture {
                            depth: elements.len() + 1,
                            name: property.clone(),
                            text: String::new(),
                        });
                    }
                }
                if capture
                    .as_ref()
                    .is_some_and(|c| elements.len() + 1 > c.depth)
                {
                    return Err("Nested XML inside a workspace property".into());
                }
                elements.push(name.to_owned());
            }
            Event::End(_) => {
                if capture.as_ref().is_some_and(|c| c.depth == elements.len()) {
                    let c = capture.take().unwrap();
                    let p = pending.last_mut().ok_or("Property outside Item")?;
                    match c.name.as_str() {
                        "Name" => p.node.name = c.text,
                        "Source" => p.source = Some(c.text),
                        "Disabled" => {
                            let v = match c.text.trim() {
                                "true" => true,
                                "false" => false,
                                _ => return Err("Invalid Disabled value".into()),
                            };
                            p.properties.insert(c.name, json!(v));
                        }
                        "RunContext" => {
                            let v = match c.text.trim() {
                                "0" => "Legacy",
                                "1" => "Server",
                                "2" => "Client",
                                "3" => "Plugin",
                                _ => return Err("Unknown Script.RunContext".into()),
                            };
                            p.properties.insert(c.name, json!(v));
                        }
                        _ => unreachable!(),
                    }
                }
                if elements.pop().as_deref() == Some("Item") {
                    let p = pending.pop().ok_or("Unbalanced Item")?;
                    if p.has_retained_child
                        || is_script(&p.node.class_name)
                        || matches!(
                            p.node.class_name.as_str(),
                            "RemoteEvent" | "RemoteFunction" | "UnreliableRemoteEvent"
                        )
                    {
                        if p.node.class_name.is_empty() {
                            return Err("Script/remote ancestor is missing class".into());
                        }
                        if result.nodes.len() >= 200_000 {
                            return Err("Input exceeds 200000 retained nodes".into());
                        }
                        if let Some(parent) = pending.last_mut() {
                            parent.has_retained_child = true;
                        }
                        if let Some(source) = p.source {
                            result
                                .sources
                                .insert(p.node.id.clone(), source.into_bytes().into());
                        }
                        if !p.properties.is_empty() {
                            result.properties.insert(p.node.id.clone(), p.properties);
                        }
                        result.nodes.push(p.node);
                    }
                }
            }
            Event::Text(text) => {
                let text = text.xml10_content();
                if let Some(c) = &mut capture {
                    c.text.push_str(&text);
                } else if elements.is_empty() && !text.trim().is_empty() {
                    return Err("Text outside Roblox document".into());
                }
            }
            Event::CData(text) => {
                if elements.is_empty() {
                    return Err("CDATA outside Roblox document".into());
                }
                if let Some(c) = &mut capture {
                    c.text.push_str(&text.xml10_content());
                }
            }
            Event::GeneralRef(reference) => {
                let value = if let Some(ch) = reference.resolve_char_ref()? {
                    ch.to_string()
                } else {
                    resolve_predefined_entity(&reference)
                        .ok_or("Unknown XML entity")?
                        .to_owned()
                };
                if elements.is_empty() {
                    return Err("Entity outside Roblox document".into());
                }
                if let Some(c) = &mut capture {
                    c.text.push_str(&value);
                }
            }
            Event::DocType(_) => return Err("DOCTYPE is not supported in Roblox input".into()),
            Event::Decl(decl) => {
                if !elements.is_empty() || root_seen || decl.version()?.as_ref() != "1.0" {
                    return Err("Unsupported XML declaration".into());
                }
            }
            Event::Eof => {
                if !root_seen || !elements.is_empty() || !pending.is_empty() {
                    return Err("Incomplete Roblox XML document".into());
                }
                break;
            }
            _ => {}
        }
        buffer.clear();
    }
    // IDs are assigned on entry, so sorting restores the source's sibling order.
    result.nodes.sort_unstable_by(|a, b| a.id.cmp(&b.id));
    finish(result, cancel)
}
