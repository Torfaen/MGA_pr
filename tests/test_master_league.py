"""离线验证消费去重、恢复、晋级和选项；不连接模拟器。"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from master_league_state import CHALLENGE_ORDER, LeagueSession, Opponent, Page, View, choose


def page_view(opponents=None, remaining=5):
    return View("opponents", frozenset(("battle", "back", *(f"refresh_{i}" for i in range(5)))), Page(tuple(opponents or [Opponent(0)] * 5), remaining))


def stable(session, view):
    session.step(view)
    return session.step(view)


def prepared(remaining=5):
    return View("preparation", frozenset(("challenge",)), remaining=remaining)


class MasterLeagueDecisions(unittest.TestCase):
    def test_fixed_order(self):
        opponents = [Opponent(0)] * 5
        for target in CHALLENGE_ORDER:
            self.assertEqual(choose(Page(tuple(opponents)), False).target, target)
            opponents[target] = Opponent(100, victory=True)
        self.assertEqual(choose(Page(tuple(opponents)), False).action, "done")

    def test_unknown_is_not_zero(self):
        self.assertEqual(choose(Page((Opponent(None),) * 5), True).action, "wait")

    def test_conflicting_results_wait(self):
        self.assertEqual(choose(Page((Opponent(5, True, True),) * 5), True).action, "wait")

    def test_default_does_not_refresh(self):
        self.assertEqual(choose(Page((Opponent(10, defeat=True),) * 5, 5), False).action, "done")

    def test_refresh_only_after_every_opponent(self):
        opponents = [Opponent(10, defeat=True)] * 5
        opponents[4] = Opponent(0)
        self.assertEqual(choose(Page(tuple(opponents), 5), True).action, "select")
        opponents[4] = Opponent(100, victory=True)
        choice = choose(Page(tuple(opponents), 5), True)
        self.assertEqual((choice.action, choice.target), ("refresh", 2))

    def test_refresh_requires_known_remaining(self):
        opponents = (Opponent(10, defeat=True),) * 5
        self.assertEqual(choose(Page(opponents), True).action, "wait")
        self.assertEqual(choose(Page(opponents, 0), True).action, "done")

    def test_two_observations_required(self):
        session = LeagueSession()
        self.assertIsNone(session.step(page_view()))
        self.assertEqual(session.step(page_view()).action, "select")

    def test_challenge_recorded_before_dispatch_and_not_resent(self):
        session = LeagueSession()
        self.assertEqual(stable(session, page_view()).target, 2)
        self.assertEqual(stable(session, page_view()).action, "battle")
        self.assertEqual(session.step(prepared()).action, "challenge")
        self.assertIn(2, session.attempted)
        # 模拟挑战点击结果不明、设备断开、旧的零分列表重新出现。
        for _ in range(3):
            self.assertIsNone(session.step(View()))
            self.assertIsNone(session.step(prepared()))
        for _ in range(6):
            self.assertIsNone(session.step(page_view()))
        self.assertEqual(session.phase, "fighting")

    def test_unknown_and_zero_challenges(self):
        session = LeagueSession(phase="preparing", target=2)
        self.assertIsNone(session.step(prepared(None)))
        self.assertFalse(session.attempted)
        self.assertEqual(session.step(prepared(0)).action, "done")

    def test_starting_on_preparation_returns_to_opponents_before_challenging(self):
        session = LeagueSession()
        view = View("preparation", frozenset(("challenge", "back")), remaining=5)
        self.assertEqual(session.step(view).action, "back_to_opponents")
        self.assertEqual(session.phase, "reading")
        self.assertEqual(session.target, -1)
        self.assertFalse(session.attempted)

    def test_sent_challenge_on_preparation_does_not_start_recovery_navigation(self):
        session = LeagueSession(phase="fighting", target=2, attempted={2})
        view = View("preparation", frozenset(("challenge", "back")), remaining=5)
        self.assertIsNone(session.step(view))
        self.assertEqual(session.attempted, {2})
        self.assertEqual(session.phase, "fighting")

    def test_skip_can_retry_after_two_visible_frames_without_resending_challenge(self):
        session = LeagueSession(phase="fighting", target=2)
        view = View("battle", frozenset(("skip",)))
        self.assertEqual(session.step(view).action, "skip")
        self.assertIsNone(session.step(view))
        self.assertEqual(session.step(view).action, "skip")
        session.step(View())
        self.assertIsNone(session.step(view))
        self.assertEqual(session.step(view).action, "skip")
        self.assertEqual(session.phase, "fighting")
        self.assertEqual(session.target, 2)

    def test_starting_in_battle_waits_for_result_without_a_new_challenge(self):
        session = LeagueSession()
        battle = View("battle", frozenset(("skip",)))
        self.assertEqual(session.step(battle).action, "skip")
        self.assertEqual(session.phase, "returning")
        self.assertEqual(session.target, -1)
        self.assertFalse(session.attempted)
        for _ in range(3):
            self.assertIsNone(session.step(battle))
            self.assertIsNone(session.step(View()))
        self.assertEqual(session.step(View("result", frozenset(("return",)))).action, "return")
        opponents = [Opponent(0)] * 5
        opponents[2] = Opponent(100, victory=True)
        self.assertEqual(stable(session, page_view(opponents)).target, 1)

    def test_download_preserves_sent_challenge_and_is_not_repeated(self):
        session = LeagueSession(phase="fighting", target=2, attempted={2})
        view = View("download", frozenset(("download",)))
        self.assertEqual(session.step(view).action, "download")
        for _ in range(4):
            self.assertIsNone(session.step(view))
        self.assertEqual(session.phase, "fighting")
        self.assertEqual(session.attempted, {2})
        self.assertIsNone(session.step(prepared()))
        self.assertIn(2, session.attempted)

    def test_download_needs_button_and_can_handle_a_later_new_dialog(self):
        session = LeagueSession(phase="preparing", target=2)
        self.assertIsNone(session.step(View("download")))
        self.assertFalse(session.download_sent)
        self.assertEqual(session.step(View("download", frozenset(("download",)))).action, "download")
        session.step(View())
        self.assertEqual(session.step(View("download", frozenset(("download",)))).action, "download")

    def test_refresh_not_resent_until_explicit_zero(self):
        session = LeagueSession(retry_defeated=True)
        before = page_view([Opponent(10, defeat=True)] * 5)
        self.assertEqual(stable(session, before).action, "refresh")
        dialog = View("refresh_dialog", frozenset(("confirm_refresh",)), remaining=5, discard_points=10)
        self.assertEqual(session.step(dialog).action, "confirm_refresh")
        self.assertIsNone(session.step(dialog))
        for points in (None, 10):
            opponents = [Opponent(10, defeat=True)] * 5
            opponents[2] = Opponent(points)
            for _ in range(4):
                self.assertIsNone(session.step(page_view(opponents, 4)))
        opponents[2] = Opponent(0)
        self.assertEqual(stable(session, page_view(opponents, 4)).action, "select")
        self.assertEqual(session.phase, "selecting")

    def test_refresh_requires_discard_points(self):
        session = LeagueSession(phase="opening_refresh", target=2)
        view = View("refresh_dialog", frozenset(("confirm_refresh",)), remaining=5)
        self.assertIsNone(session.step(view))
        self.assertEqual(session.phase, "opening_refresh")

    def test_consumed_target_cannot_be_reselected_after_home_recovery(self):
        session = LeagueSession(attempted={2}, phase="fighting", target=2)
        self.assertEqual(session.step(View("league", frozenset(("opponents",)))).action, "opponents")
        self.assertEqual(stable(session, page_view()).target, 1)
        self.assertIn(2, session.attempted)

    def test_rank_up_resets_attempted_only_after_continue_and_new_list(self):
        session = LeagueSession(phase="returning", target=2, attempted={0, 1, 2, 3, 4})
        self.assertEqual(session.step(View("continue", frozenset(("continue",)))).action, "continue")
        self.assertEqual(stable(session, page_view()).target, 2)
        self.assertFalse(session.attempted)

    def test_continue_limit(self):
        session = LeagueSession()
        view = View("continue", frozenset(("continue",)))
        for _ in range(3):
            self.assertEqual(session.step(view).action, "continue")
        self.assertIsNone(session.step(view))

    def test_auto_formation_sequence(self):
        session = LeagueSession(auto_formation=True)
        sequence = (
            ("league", "open_formation"), ("formation", "auto_form"),
            ("auto_dialog", "confirm_auto"), ("formation", "confirm_formation"),
            ("empty_formation", "confirm_empty"), ("league", "opponents"),
        )
        for kind, action in sequence:
            self.assertEqual(session.step(View(kind, frozenset((action,)))).action, action)
        self.assertEqual(session.formation_stage, "done")

    def test_missing_button_does_not_advance_formation(self):
        session = LeagueSession(auto_formation=True)
        self.assertIsNone(session.step(View("league")))
        self.assertEqual(session.formation_stage, "pending")

    def test_formation_navigation_can_retry_without_repeating_challenge(self):
        session = LeagueSession(auto_formation=True)
        for kind, action in (("league", "open_formation"), ("formation", "auto_form"), ("auto_dialog", "confirm_auto"), ("formation", "confirm_formation")):
            view = View(kind, frozenset((action,)))
            self.assertEqual(session.step(view).action, action)
            self.assertEqual(session.step(view).action, action)
        self.assertFalse(session.attempted)


if __name__ == "__main__":
    unittest.main()
