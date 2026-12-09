//! BSS snapshot policy. The input AHL is always read-only.
use crate::{Node, Result, control::CancelToken};
use serde_json::{Value, json};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::Arc;

pub(super) fn clean_bss(
    nodes: &mut Vec<Node>,
    sources: &mut HashMap<String, Arc<[u8]>>,
    properties: &mut HashMap<String, BTreeMap<String, Value>>,
    cancel: &CancelToken,
) -> Result<Value> {
    let by_id: HashMap<_, _> = nodes.iter().map(|node| (node.id.as_str(), node)).collect();
    let mut children: HashMap<&str, Vec<&Node>> = HashMap::new();
    for node in nodes.iter() {
        if let Some(parent) = node.parent_id.as_deref() {
            children.entry(parent).or_default().push(node);
        }
    }
    let players: HashSet<_> = nodes
        .iter()
        .filter(|node| node.class_name == "Player")
        .map(|node| node.name.as_str())
        .collect();
    let mut removed = HashSet::new();
    let mut reasons = BTreeMap::<&str, usize>::new();
    for node in nodes.iter() {
        cancel.check()?;
        let branch = children.get(node.id.as_str());
        let workspace_child = node
            .parent_id
            .as_deref()
            .and_then(|id| by_id.get(id))
            .is_some_and(|parent| parent.class_name == "Workspace");
        // In this BSS export profile player models contain Animate, Health and a hive backpack.
        let character_shape = branch.is_some_and(|list| {
            list.iter()
                .any(|child| child.name == "Animate" && child.class_name == "LocalScript")
                && list
                    .iter()
                    .any(|child| child.name == "Health" && child.class_name == "Script")
                && list.iter().any(|child| child.name.ends_with("Port-O-Hive"))
        });
        let root_reason =
            if node.parent_id.is_none() && node.class_name == "RobloxReplicatedStorage" {
                Some("robloxSystemNodes")
            } else if node.class_name == "Player"
                || (workspace_child
                    && node.class_name == "Model"
                    && (players.contains(node.name.as_str()) || character_shape))
            {
                Some("sessionPlayerNodes")
            } else {
                None
            };
        let mut ancestry = Some(node);
        let mut onett_sound = false;
        if node.name == "CharacterSoundEvent" && node.class_name == "RemoteEvent" {
            let mut onett = false;
            let mut workspace = false;
            while let Some(ancestor) = ancestry {
                onett |= matches!(ancestor.name.as_str(), "Onett" | "OnettNPC");
                workspace |= ancestor.parent_id.is_none() && ancestor.class_name == "Workspace";
                ancestry = ancestor
                    .parent_id
                    .as_deref()
                    .and_then(|id| by_id.get(id).copied());
            }
            onett_sound = onett && workspace;
        }
        if let Some(reason) = root_reason.or(onett_sound.then_some("onettCharacterSoundNodes")) {
            let mut stack = vec![node];
            while let Some(entry) = stack.pop() {
                cancel.check()?;
                if removed.insert(entry.id.clone()) {
                    *reasons.entry(reason).or_default() += 1;
                    stack.extend(
                        children
                            .get(entry.id.as_str())
                            .into_iter()
                            .flatten()
                            .copied(),
                    );
                }
            }
        }
    }
    let services = [
        "Workspace",
        "ReplicatedStorage",
        "Players",
        "Chat",
        "ReplicatedFirst",
        "StarterGui",
        "StarterPlayer",
    ];
    let detached: Vec<_> = nodes
        .iter()
        .filter(|node| {
            node.parent_id.is_none()
                && !removed.contains(&node.id)
                && !services.contains(&node.class_name.as_str())
        })
        .map(|node| node.id.clone())
        .collect();
    let storage_id = nodes
        .iter()
        .find(|node| node.parent_id.is_none() && node.class_name == "ReplicatedStorage")
        .map(|node| node.id.clone())
        .ok_or("BSS cleanup requires ReplicatedStorage")?;
    let mut archive_id = "potassium-detached".to_owned();
    while by_id.contains_key(archive_id.as_str()) {
        archive_id.push('_');
    }
    let mut archive_name = "_Detached".to_owned();
    while children
        .get(storage_id.as_str())
        .is_some_and(|list| list.iter().any(|node| node.name == archive_name))
    {
        archive_name.push('_');
    }
    nodes.retain(|node| !removed.contains(&node.id));
    sources.retain(|id, _| !removed.contains(id));
    properties.retain(|id, _| !removed.contains(id));
    let detached_set: HashSet<_> = detached.iter().collect();
    for node in nodes.iter_mut() {
        if detached_set.contains(&node.id) {
            node.parent_id = Some(archive_id.clone());
        }
    }
    if !detached.is_empty() {
        nodes.push(Node {
            id: archive_id.clone(),
            parent_id: Some(storage_id),
            name: archive_name,
            class_name: "Folder".into(),
            source_file: None,
            status: None,
            error: None,
        });
    }
    Ok(
        json!({"policy":"bss-session-clean-v1", "placeId":1537690962,
        "removedNodeCounts":reasons, "detachedRootIds":detached, "archiveId":archive_id,
        "originalDetachedParent":null,
        "playerDetection":"Player instances, matching Workspace model names, or Animate LocalScript + Health Script + Port-O-Hive child"}),
    )
}
