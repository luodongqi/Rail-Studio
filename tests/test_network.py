"""Pure interface selection checks. No socket, elevation or PLC traffic."""
from dataclasses import replace
import unittest

from rail_studio.network import Adapter, wired_candidates


class WiredSelectionTest(unittest.TestCase):
    def setUp(self):
        self.card = Adapter('wired-a', 3, 'A', '', '', '', '', '')

    def test_auto_ignores_ineligible_cards(self):
        other = replace(self.card, guid='wired-b', index=5, issue='route')
        self.assertEqual(wired_candidates([other, self.card]), [self.card])
        with self.assertRaisesRegex(RuntimeError, '路由'):
            wired_candidates([other, self.card], other)

    def test_selection_follows_guid_not_recycled_index(self):
        moved = replace(self.card, index=9)
        other = replace(self.card, guid='wired-b')
        self.assertEqual(wired_candidates([other, moved], self.card), [moved])
        with self.assertRaisesRegex(RuntimeError, '刷新'):
            wired_candidates([other], self.card)

    def test_no_active_port(self):
        with self.assertRaisesRegex(RuntimeError, '没有在线'):
            wired_candidates([])
