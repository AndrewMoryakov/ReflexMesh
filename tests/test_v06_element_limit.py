"""Which candidates survive the element limit (no browser needed)."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from reflexmesh.adapters.system_one.browser_adapter import within_limit


def node(tag, ax=None, cursor=None, **attributes):
    return SimpleNamespace(tag_name=tag, ax_node=SimpleNamespace(role=ax), attributes=attributes,
                           snapshot_node=SimpleNamespace(cursor_style=cursor))


def page(*nodes):
    return ({"elements": {str(i): f"n{i}" for i in range(1, len(nodes) + 1)}},
            {i: item for i, item in enumerate(nodes, 1)})


class ElementLimit(unittest.TestCase):
    def test_up_to_the_limit_nothing_changes(self):
        candidates, nodes = page(node("td", "cell"), node("a", "link"), node("tr", "row"))
        self.assertIs(within_limit(candidates, nodes, limit=3), candidates)

    def test_past_the_limit_bare_cells_and_rows_go_last_and_page_order_stays(self):
        candidates, nodes = page(node("tr", "row"), node("td", "cell"), node("a", "link"), node("div", "gridcell"),
                                 node("button", "button"), node("a", "link"))
        self.assertEqual(list(within_limit(candidates, nodes, limit=3)["elements"]), ["3", "5", "6"])

    def test_a_cell_or_row_that_can_be_acted_on_counts_as_a_control(self):
        candidates, nodes = page(node("td", "cell"), node("tr", "row", cursor="pointer"), node("td", "cell", onclick="x()"),
                                 node("div", "row", tabindex="0"), node("a", "link"))
        self.assertEqual(list(within_limit(candidates, nodes, limit=4)["elements"]), ["2", "3", "4", "5"])

    def test_controls_alone_past_the_limit_are_cut_in_page_order(self):
        candidates, nodes = page(*(node("a", "link") for _ in range(5)))
        self.assertEqual(list(within_limit(candidates, nodes, limit=3)["elements"]), ["1", "2", "3"])

    def test_listener_declared_role_and_editing_make_a_cell_a_control(self):
        heard = node("td", "cell")
        heard.has_js_click_listener = True
        candidates, nodes = page(node("td", "cell"), heard, node("td", "button", role="button"),
                                 node("td", "cell", contenteditable=""), node("td", "cell", contenteditable="false"))
        self.assertEqual(list(within_limit(candidates, nodes, limit=3)["elements"]), ["2", "3", "4"])

    def test_a_text_field_is_never_a_bare_cell_and_dropdown_options_are_left_alone(self):
        candidates, nodes = page(node("td", "cell"), node("td", "cell"), node("input", "textbox"))
        candidates["text_fields"] = {"2": "a", "3": "b"}
        candidates["options"] = {f"9:{i}": str(i) for i in range(5)}
        kept = within_limit(candidates, nodes, limit=2)
        self.assertEqual(list(kept["elements"]), ["2", "3"])
        self.assertEqual(list(kept["text_fields"]), ["2", "3"])
        self.assertEqual(list(kept["options"]), [f"9:{i}" for i in range(5)])


if __name__ == "__main__":
    unittest.main()
