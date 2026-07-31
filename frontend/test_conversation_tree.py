"""Unit tests for ChatGPT-style conversation tree branching."""

from __future__ import annotations

from conversation_tree import (
    ROOT_ID,
    add_message,
    branch_user_edit,
    from_flat_messages,
    navigate_sibling,
    new_tree,
    prepare_regenerate,
    sibling_position,
    visible_messages,
)


def test_linear_path_from_flat() -> None:
    tree = from_flat_messages(
        [
            {"role": "user", "content": "q1"},
            {"role": "assistant", "content": "a1"},
        ]
    )
    msgs = visible_messages(tree)
    assert [m["content"] for m in msgs] == ["q1", "a1"]
    assert msgs[0]["sibling_count"] == 1
    assert msgs[1]["sibling_count"] == 1


def test_regenerate_creates_assistant_sibling() -> None:
    tree = new_tree()
    u1 = add_message(tree, ROOT_ID, {"role": "user", "content": "visa"})
    a1 = add_message(tree, u1, {"role": "assistant", "content": "first", "query": "visa"})
    query, parent, _meta = prepare_regenerate(tree, a1)
    assert query == "visa"
    assert parent == u1
    assert tree["current_node"] == u1
    a2 = add_message(tree, parent, {"role": "assistant", "content": "second", "query": "visa"})
    assert sibling_position(tree, a2) == (2, 2)
    assert [m["content"] for m in visible_messages(tree)] == ["visa", "second"]
    navigate_sibling(tree, a2, -1)
    assert [m["content"] for m in visible_messages(tree)] == ["visa", "first"]


def test_edit_creates_user_sibling_keeps_old_branch() -> None:
    tree = new_tree()
    u1 = add_message(tree, ROOT_ID, {"role": "user", "content": "old"})
    add_message(tree, u1, {"role": "assistant", "content": "reply-old"})
    u2 = branch_user_edit(tree, u1, "new")
    add_message(tree, u2, {"role": "assistant", "content": "reply-new"})
    assert [m["content"] for m in visible_messages(tree)] == ["new", "reply-new"]
    assert sibling_position(tree, u2) == (2, 2)
    navigate_sibling(tree, u2, -1)
    assert [m["content"] for m in visible_messages(tree)] == ["old", "reply-old"]


def test_navigate_dives_to_deepest_descendant() -> None:
    tree = new_tree()
    u1 = add_message(tree, ROOT_ID, {"role": "user", "content": "u"})
    a1 = add_message(tree, u1, {"role": "assistant", "content": "a1"})
    u2 = add_message(tree, a1, {"role": "user", "content": "follow"})
    add_message(tree, u2, {"role": "assistant", "content": "a2"})
    # Branch a sibling of a1 without follow-ups.
    tree["current_node"] = u1
    a1b = add_message(tree, u1, {"role": "assistant", "content": "a1-alt"})
    assert [m["content"] for m in visible_messages(tree)] == ["u", "a1-alt"]
    navigate_sibling(tree, a1b, -1)
    assert [m["content"] for m in visible_messages(tree)] == ["u", "a1", "follow", "a2"]
