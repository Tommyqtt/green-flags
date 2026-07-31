"""ChatGPT-style conversation tree (mapping + current_node).

Mirrors the OpenAI chat export shape:

- ``mapping``: id → {id, parent, children, message}
- ``current_node``: leaf (or deepest node) on the active branch
- Visible transcript = path from root → ``current_node``
- Edit user = new sibling under the same parent (old subtree kept off-path)
- Regenerate assistant = new sibling under the same user parent
- Version arrows = navigate siblings, then dive to deepest descendant
"""

from __future__ import annotations

import uuid
from typing import Any

ROOT_ID = "client-created-root"


def new_tree() -> dict[str, Any]:
    return {
        "mapping": {
            ROOT_ID: {
                "id": ROOT_ID,
                "parent": None,
                "children": [],
                "message": None,
            }
        },
        "current_node": ROOT_ID,
    }


def is_tree(value: Any) -> bool:
    return isinstance(value, dict) and isinstance(value.get("mapping"), dict) and "current_node" in value


def from_flat_messages(messages: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Build a linear chain tree from a legacy flat transcript."""
    tree = new_tree()
    parent_id = ROOT_ID
    for msg in messages or []:
        if not msg.get("content") and msg.get("role") != "assistant":
            continue
        parent_id = add_message(tree, parent_id, dict(msg))
    return tree


def ensure_tree(value: Any) -> dict[str, Any]:
    if is_tree(value):
        return value
    if isinstance(value, list):
        return from_flat_messages(value)
    return new_tree()


def _node(tree: dict[str, Any], node_id: str) -> dict[str, Any]:
    return tree["mapping"][node_id]


def add_message(
    tree: dict[str, Any],
    parent_id: str,
    message: dict[str, Any],
    *,
    node_id: str | None = None,
    set_current: bool = True,
) -> str:
    """Append ``message`` as a child of ``parent_id`` and return the new node id."""
    if parent_id not in tree["mapping"]:
        raise KeyError(f"unknown parent_id: {parent_id}")
    nid = node_id or str(uuid.uuid4())
    payload = dict(message)
    payload.setdefault("id", nid)
    tree["mapping"][nid] = {
        "id": nid,
        "parent": parent_id,
        "children": [],
        "message": payload,
    }
    _node(tree, parent_id)["children"].append(nid)
    if set_current:
        tree["current_node"] = nid
    return nid


def deepest_descendant(tree: dict[str, Any], node_id: str) -> str:
    """ChatGPT navigation: after picking a sibling, follow the latest child chain."""
    current = node_id
    while True:
        children = _node(tree, current)["children"]
        if not children:
            return current
        current = children[-1]


def path_ids(tree: dict[str, Any]) -> list[str]:
    """Root → current path, excluding the synthetic root."""
    ids: list[str] = []
    current = tree.get("current_node") or ROOT_ID
    mapping = tree["mapping"]
    while current and current != ROOT_ID:
        if current not in mapping:
            break
        ids.append(current)
        current = mapping[current].get("parent")
    ids.reverse()
    return ids


def sibling_ids(tree: dict[str, Any], node_id: str) -> list[str]:
    node = _node(tree, node_id)
    parent_id = node.get("parent")
    if not parent_id:
        return [node_id]
    return list(_node(tree, parent_id)["children"])


def sibling_position(tree: dict[str, Any], node_id: str) -> tuple[int, int]:
    sibs = sibling_ids(tree, node_id)
    try:
        index = sibs.index(node_id)
    except ValueError:
        return 1, 1
    return index + 1, len(sibs)


def navigate_sibling(tree: dict[str, Any], node_id: str, delta: int) -> str:
    """Move to a sibling branch and land on its deepest descendant."""
    sibs = sibling_ids(tree, node_id)
    if len(sibs) < 2:
        return tree["current_node"]
    index = sibs.index(node_id)
    next_id = sibs[(index + delta) % len(sibs)]
    leaf = deepest_descendant(tree, next_id)
    tree["current_node"] = leaf
    return leaf


def visible_messages(tree: dict[str, Any]) -> list[dict[str, Any]]:
    """Linearize the active branch for rendering / export."""
    out: list[dict[str, Any]] = []
    ids = path_ids(tree)
    for i, nid in enumerate(ids):
        node = _node(tree, nid)
        msg = dict(node["message"] or {})
        index, total = sibling_position(tree, nid)
        msg["id"] = nid
        msg["parent_id"] = node.get("parent")
        msg["sibling_index"] = index
        msg["sibling_count"] = total
        msg["is_leaf"] = i == len(ids) - 1
        out.append(msg)
    return out


def has_messages(tree: dict[str, Any]) -> bool:
    return bool(path_ids(tree))


def current_message(tree: dict[str, Any]) -> dict[str, Any] | None:
    nid = tree.get("current_node")
    if not nid or nid == ROOT_ID:
        return None
    node = tree["mapping"].get(nid)
    if not node or not node.get("message"):
        return None
    return dict(node["message"])


def attach_parent_id(tree: dict[str, Any]) -> str:
    """Parent id for the next user message (current leaf, or root)."""
    current = tree.get("current_node") or ROOT_ID
    if current not in tree["mapping"]:
        return ROOT_ID
    return current


def branch_user_edit(tree: dict[str, Any], node_id: str, content: str) -> str:
    """Edit = new user sibling under the same parent (ChatGPT branch)."""
    node = _node(tree, node_id)
    message = node.get("message") or {}
    if message.get("role") != "user":
        raise ValueError("edit only applies to user messages")
    parent_id = node.get("parent") or ROOT_ID
    return add_message(
        tree,
        parent_id,
        {
            "role": "user",
            "content": content,
        },
    )


def prepare_regenerate(tree: dict[str, Any], assistant_node_id: str) -> tuple[str, str, dict[str, Any]]:
    """Regenerate = keep user parent; next assistant becomes a new sibling.

    Returns ``(query, user_parent_id, prior_assistant_meta)``.
    Sets ``current_node`` to the user parent so the new reply attaches there.
    """
    node = _node(tree, assistant_node_id)
    message = node.get("message") or {}
    if message.get("role") != "assistant":
        raise ValueError("regenerate only applies to assistant messages")
    parent_id = node.get("parent")
    if not parent_id or parent_id == ROOT_ID:
        raise ValueError("assistant node missing user parent")
    parent_msg = (_node(tree, parent_id).get("message") or {})
    if parent_msg.get("role") != "user":
        raise ValueError("assistant parent must be a user message")
    query = str(message.get("query") or parent_msg.get("content") or "").strip()
    if not query:
        raise ValueError("missing query for regenerate")
    tree["current_node"] = parent_id
    meta = {
        "platforms": list(message.get("platforms") or []),
        "max_iterations": message.get("max_iterations"),
        "deep_mode": message.get("deep_mode"),
    }
    return query, parent_id, meta


def find_user_parent_for_run(tree: dict[str, Any], query: str) -> str | None:
    """If current leaf is a matching user turn with no need to re-append, return its id."""
    current = tree.get("current_node") or ROOT_ID
    if current == ROOT_ID:
        return None
    node = _node(tree, current)
    msg = node.get("message") or {}
    if msg.get("role") == "user" and str(msg.get("content") or "") == query:
        return current
    return None


def export_payload(tree: dict[str, Any], *, session_id: str | None, topic_id: str | None) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "topic_id": topic_id,
        "conversation": {
            "mapping": tree.get("mapping"),
            "current_node": tree.get("current_node"),
        },
        "messages": visible_messages(tree),
    }
