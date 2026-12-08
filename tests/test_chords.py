from myna import win32 as w
from myna.hotkeys import ChordMachine, parse_keys

LC, LS, LA, LW, RC, RA, RS = w.VK_LCONTROL, w.VK_LSHIFT, w.VK_LMENU, w.VK_LWIN, w.VK_RCONTROL, w.VK_RMENU, w.VK_RSHIFT
LEFT, D, Z, ESC = 0x25, 0x44, w.VK_Z, w.VK_ESCAPE


def machine(alias=True):
    return ChordMachine(parse_keys(["lctrl", "lwin"]), parse_keys(["lctrl", "lshift", "lwin"]),
                        parse_keys(["lctrl", "lalt", "lwin"]), parse_keys(["lalt", "lshift", "z"]),
                        alias_enabled=alias, tap_ms=300)


def run(m, events):
    """events: (vk, 'd'|'u', t[, scan]) -> list of (kind, mode), plus swallow/mask flags per event."""
    acts, flags = [], []
    for ev in events:
        vk, kind, t = ev[:3]
        scan = ev[3] if len(ev) > 3 else 0
        d = m.feed(vk, scan, kind == "u", t)
        acts += [(a.kind, a.mode) for a in d.actions]
        flags.append((d.swallow, d.mask))
    return acts, flags


def test_tap_is_hands_free_then_next_press_stops():
    m = machine()
    acts, flags = run(m, [(LC, "d", 0), (LW, "d", 20), (LW, "u", 150), (LC, "u", 170)])
    assert acts == [("start", "dictate"), ("handsfree", "dictate")]
    assert flags[1] == (False, True)  # mask injected when the chord arms
    assert m.state == "free"
    acts, _ = run(m, [(LC, "d", 5000), (LW, "d", 5020), (LW, "u", 5100), (LC, "u", 5120)])
    assert acts == [("stop", "dictate")]
    assert m.state == "idle"


def test_win_first_then_ctrl_also_arms():
    m = machine()
    acts, _ = run(m, [(LW, "d", 0), (LC, "d", 30), (LC, "u", 900), (LW, "u", 910)])
    assert acts == [("start", "dictate"), ("stop", "dictate")]


def test_hold_is_push_to_talk():
    m = machine()
    acts, _ = run(m, [(LC, "d", 0), (LW, "d", 10), (LW, "u", 2000), (LC, "u", 2010)])
    assert acts == [("start", "dictate"), ("stop", "dictate")]
    assert m.state == "idle"


def test_windows_chord_aborts_silently_and_passes_keys():
    m = machine()
    acts, flags = run(m, [(LC, "d", 0), (LW, "d", 10), (LEFT, "d", 80), (LEFT, "u", 120), (LW, "u", 200), (LC, "u", 210)])
    assert acts == [("start", "dictate"), ("abort", "dictate")]
    assert all(not s for s, _ in flags)  # nothing swallowed
    assert m.state == "idle"
    acts, _ = run(m, [(LC, "d", 1000), (LW, "d", 1010), (D, "d", 1050)])
    assert acts[-1] == ("abort", "dictate")


def test_adding_alt_switches_to_command():
    m = machine()
    acts, flags = run(m, [(LC, "d", 0), (LW, "d", 10), (LA, "d", 400), (LW, "u", 1500), (LA, "u", 1510), (LC, "u", 1520)])
    assert acts == [("start", "dictate"), ("mode", "command"), ("stop", "command")]
    assert flags[2] == (False, True)


def test_command_chord_directly():
    m = machine()
    acts, _ = run(m, [(LC, "d", 0), (LA, "d", 10), (LW, "d", 20), (LW, "u", 900), (LA, "u", 905), (LC, "u", 910)])
    assert acts == [("start", "command"), ("stop", "command")]


def test_releasing_alt_keeps_command_mode():
    m = machine()
    acts, _ = run(m, [(LC, "d", 0), (LA, "d", 10), (LW, "d", 20), (LA, "u", 600), (LW, "u", 1200), (LC, "u", 1210)])
    assert acts == [("start", "command"), ("stop", "command")]


def test_alias_and_alias_off():
    m = machine()
    acts, _ = run(m, [(LC, "d", 0), (LS, "d", 5), (LW, "d", 10), (LW, "u", 800), (LS, "u", 805), (LC, "u", 810)])
    assert acts == [("start", "dictate"), ("stop", "dictate")]
    m = machine(alias=False)
    acts, _ = run(m, [(LC, "d", 0), (LS, "d", 5), (LW, "d", 10), (LW, "u", 800), (LS, "u", 805), (LC, "u", 810)])
    assert acts == []


def test_altgr_never_triggers():
    m = machine()
    acts, _ = run(m, [(LW, "d", 0), (LC, "d", 10, 0x21D), (RA, "d", 10), (RA, "u", 300), (LC, "u", 300, 0x21D), (LW, "u", 310)])
    assert acts == []


def test_right_hand_keys_do_not_match():
    m = machine()
    acts, _ = run(m, [(RC, "d", 0), (LW, "d", 10), (LW, "u", 800), (RC, "u", 810)])
    assert acts == []
    acts, _ = run(m, [(LC, "d", 1000), (LW, "d", 1010), (RS, "d", 1100)])
    assert acts == [("start", "dictate"), ("abort", "dictate")]


def test_office_key_combo_aborts():
    m = machine()
    acts, _ = run(m, [(LC, "d", 0), (LS, "d", 1), (LA, "d", 2), (LW, "d", 3), (LW, "u", 50), (LA, "u", 51), (LS, "u", 52), (LC, "u", 53)])
    assert acts == []  # the four-key set never arms
    acts, _ = run(m, [(LC, "d", 100), (LW, "d", 101), (LS, "d", 102), (LA, "d", 103), (LW, "u", 150), (LA, "u", 151), (LS, "u", 152), (LC, "u", 153)])
    assert acts == [("start", "dictate"), ("abort", "dictate")]
    assert m.state == "idle"


def test_escape_cancels_and_is_swallowed():
    m = machine()
    acts, flags = run(m, [(LC, "d", 0), (LW, "d", 10), (LW, "u", 100), (LC, "u", 110), (ESC, "d", 3000), (ESC, "u", 3050)])
    assert acts == [("start", "dictate"), ("handsfree", "dictate"), ("cancel", "dictate")]
    assert flags[4][0] and flags[5][0]
    assert m.state == "idle"
    _, flags = run(m, [(ESC, "d", 9000), (ESC, "u", 9010)])
    assert flags == [(False, False), (False, False)]  # Esc is untouched when idle


def test_escape_while_holding():
    m = machine()
    acts, flags = run(m, [(LC, "d", 0), (LW, "d", 10), (ESC, "d", 500), (ESC, "u", 550), (LW, "u", 900), (LC, "u", 910)])
    assert acts == [("start", "dictate"), ("cancel", "dictate")]
    assert flags[2][0] and flags[3][0]
    assert m.state == "idle"


def test_paste_last_chord():
    m = machine()
    acts, flags = run(m, [(LA, "d", 0), (LS, "d", 10), (Z, "d", 20), (Z, "d", 60), (Z, "u", 90), (LS, "u", 100), (LA, "u", 110)])
    assert acts == [("paste_last", None)]
    assert flags[2] == (True, True) and flags[3][0] and flags[4][0]


def test_autorepeat_is_ignored():
    m = machine()
    acts, _ = run(m, [(LC, "d", 0), (LC, "d", 30), (LW, "d", 40), (LW, "d", 70), (LW, "d", 100), (LW, "u", 1000), (LC, "u", 1001)])
    assert acts == [("start", "dictate"), ("stop", "dictate")]


def test_chord_not_armed_while_typing_a_letter():
    m = machine()
    acts, _ = run(m, [(D, "d", 0), (LC, "d", 10), (LW, "d", 20)])
    assert acts == []


def test_stale_keys_are_dropped_with_async_check():
    m = machine()
    m.down.add(LW)  # Win+L locked the screen and the Win key-up never reached the hook
    m.async_state = lambda vk: False
    acts, _ = run(m, [(LC, "d", 0)])
    assert acts == []  # stale Win must not turn a lone Ctrl into the chord
    m.async_state = None


def test_pause_blocks_new_sessions():
    m = machine()
    m.paused = True
    acts, _ = run(m, [(LC, "d", 0), (LW, "d", 10), (LW, "u", 100), (LC, "u", 110)])
    assert acts == []


def test_reset_reports_interrupt_when_recording():
    m = machine()
    run(m, [(LC, "d", 0), (LW, "d", 10), (LW, "u", 100), (LC, "u", 110)])
    acts = m.reset(5000)
    assert [a.kind for a in acts] == ["interrupt"]
    assert m.state == "idle"


def test_capture_mode_reports_chord_set():
    m = machine()
    m.begin_capture()
    d1 = m.feed(LC, 0, False, 0)
    m.feed(LA, 0, False, 5)
    m.feed(LW, 0, False, 10)
    m.feed(LW, 0, True, 200)
    m.feed(LA, 0, True, 210)
    d = m.feed(LC, 0, True, 220)
    assert d1.mask
    got = [a for a in d.actions if a.kind == "captured"]
    assert got and got[0].payload == frozenset({LC, LA, LW})
    assert m.capture is None


# --- solo key (one plain key, e.g. backtick) ---------------------------------------------
BT = 0xC0


def solo_machine():
    return ChordMachine(parse_keys(["lctrl", "lwin"]), parse_keys(["lctrl", "lshift", "lwin"]),
                        parse_keys(["lctrl", "lalt", "lwin"]), parse_keys(["lalt", "lshift", "z"]),
                        tap_ms=300, solo=BT)


def test_solo_tap_is_hands_free_and_next_tap_stops_and_is_swallowed():
    m = solo_machine()
    acts, flags = run(m, [(BT, "d", 0), (BT, "u", 120)])
    assert acts == [("start", "dictate"), ("handsfree", "dictate")]
    assert flags == [(True, False), (True, False)]  # the ` never reaches the app, no mask key
    assert m.state == "free"
    acts, flags = run(m, [(BT, "d", 4000), (BT, "u", 4100)])
    assert acts == [("stop", "dictate")]
    assert flags == [(True, False), (True, False)]
    assert m.state == "idle"


def test_solo_hold_is_push_to_talk_and_autorepeat_is_swallowed():
    m = solo_machine()
    acts, flags = run(m, [(BT, "d", 0), (BT, "d", 500), (BT, "d", 530), (BT, "u", 2000)])
    assert acts == [("start", "dictate"), ("stop", "dictate")]
    assert all(s for s, _ in flags)
    assert m.state == "idle"


def test_solo_with_a_modifier_passes_through():
    m = solo_machine()
    acts, flags = run(m, [(LS, "d", 0), (BT, "d", 50), (BT, "u", 100), (LS, "u", 150)])
    assert acts == []
    assert not any(s for s, _ in flags)  # Shift+` still types ~
    assert m.state == "idle"


def test_solo_then_another_key_aborts_and_esc_cancels():
    m = solo_machine()
    acts, _ = run(m, [(BT, "d", 0), (D, "d", 80), (D, "u", 120), (BT, "u", 200)])
    assert acts == [("start", "dictate"), ("abort", "dictate")]
    assert m.state == "idle"
    acts, flags = run(m, [(BT, "d", 1000), (BT, "u", 1100), (ESC, "d", 3000), (ESC, "u", 3050)])
    assert acts == [("start", "dictate"), ("handsfree", "dictate"), ("cancel", "dictate")]
    assert flags[2] == (True, False)
    assert m.state == "idle"


def test_solo_off_by_default_types_normally():
    m = machine()
    acts, flags = run(m, [(BT, "d", 0), (BT, "u", 80)])
    assert acts == [] and not any(s for s, _ in flags)


def test_chord_still_works_with_solo_on():
    m = solo_machine()
    acts, _ = run(m, [(LC, "d", 0), (LW, "d", 10), (LW, "u", 2000), (LC, "u", 2010)])
    assert acts == [("start", "dictate"), ("stop", "dictate")]
    assert m.state == "idle"


def test_solo_works_after_a_lost_modifier_key_up():
    # a Ctrl key-up went to an elevated window, so `down` kept Ctrl and every ` typed through
    m = solo_machine()
    m.down.add(LC)
    m.async_state = lambda vk: False
    acts, flags = run(m, [(BT, "d", 0), (BT, "u", 120)])
    assert acts == [("start", "dictate"), ("handsfree", "dictate")]
    assert flags[0] == (True, False)


def test_stuck_dead_state_recovers_on_next_press():
    # dead + a lost key-up never returned to idle, which blocked the chord and the solo key
    m = solo_machine()
    m.down.add(LW)
    m.state = "dead"
    m.async_state = lambda vk: False
    acts, _ = run(m, [(BT, "d", 0), (BT, "u", 120)])
    assert acts == [("start", "dictate"), ("handsfree", "dictate")]
    m2 = solo_machine()
    m2.down.add(RS)
    m2.state = "dead"
    m2.async_state = lambda vk: vk in (LC, LW)  # the chord keys really are held; the stale Shift is not
    acts, _ = run(m2, [(LC, "d", 0), (LW, "d", 10), (LW, "u", 2000), (LC, "u", 2010)])
    assert acts == [("start", "dictate"), ("stop", "dictate")]


def test_really_held_modifier_still_blocks_solo():
    m = solo_machine()
    m.down.add(LS)
    m.async_state = lambda vk: vk == LS
    acts, flags = run(m, [(BT, "d", 0), (BT, "u", 80)])
    assert acts == [] and not any(s for s, _ in flags)


# --- chords.ignore_apps: a game in front gets its keys untouched -------------------------------------
def ignoring_machine(front):
    """front: one-item list holding True while the ignored app (WoW) is in front."""
    return ChordMachine(parse_keys(["lctrl", "lwin"]), parse_keys(["lctrl", "lshift", "lwin"]),
                        parse_keys(["lctrl", "lalt", "lwin"]), parse_keys(["lalt", "lshift", "z"]),
                        tap_ms=300, solo=BT, ignore_fg=lambda: front[0])


def test_ignored_app_gets_chord_solo_and_paste_untouched():
    front = [True]
    m = ignoring_machine(front)
    acts, flags = run(m, [(LC, "d", 0), (LW, "d", 20), (LW, "u", 150), (LC, "u", 170),
                          (BT, "d", 400), (BT, "u", 450),
                          (LA, "d", 900), (LS, "d", 910), (Z, "d", 920), (Z, "u", 950), (LS, "u", 960), (LA, "u", 970)])
    assert acts == []
    assert flags == [(False, False)] * len(flags)  # nothing swallowed, no mask key: WoW sees every key
    assert m.state == "idle" and not m.down


def test_ignored_app_lets_a_running_dictation_stop():
    front = [False]
    m = ignoring_machine(front)
    acts, _ = run(m, [(BT, "d", 0), (BT, "u", 100)])
    assert acts == [("start", "dictate"), ("handsfree", "dictate")]
    front[0] = True  # alt-tabbed into the game mid-dictation
    acts, flags = run(m, [(BT, "d", 3000), (BT, "u", 3100)])
    assert acts == [("stop", "dictate")]
    assert flags == [(True, False), (True, False)]


def test_leaving_the_ignored_app_turns_chords_back_on():
    front = [True]
    m = ignoring_machine(front)
    run(m, [(LC, "d", 0), (LW, "d", 20)])  # held while the game is in front: not tracked
    run(m, [(LW, "u", 100), (LC, "u", 120)])
    front[0] = False
    acts, _ = run(m, [(LC, "d", 1000), (LW, "d", 1020), (LW, "u", 1100), (LC, "u", 1120)])
    assert acts == [("start", "dictate"), ("handsfree", "dictate")]


def test_ignore_check_only_runs_for_chord_keys():
    calls = []
    m = ChordMachine(parse_keys(["lctrl", "lwin"]), parse_keys(["lctrl", "lshift", "lwin"]),
                     parse_keys(["lctrl", "lalt", "lwin"]), parse_keys(["lalt", "lshift", "z"]),
                     tap_ms=300, solo=BT, ignore_fg=lambda: calls.append(1) or True)
    run(m, [(D, "d", 0), (D, "u", 50), (LEFT, "d", 100), (LEFT, "u", 150)])
    assert calls == []  # ordinary typing never looks up the foreground app


def test_talk_keys_prefers_the_one_key_shortcut():
    from myna.hotkeys import talk_keys

    class S(dict):
        def get(self, k, d=None):
            return super().get(k, d)
    assert talk_keys(S({"chords.dictate": ["lctrl", "lwin"]})) == "Ctrl+Win"
    assert talk_keys(S({"chords.dictate": ["lctrl", "lwin"], "chords.solo_dictate": "backtick"})) == "` ~"
    assert talk_keys(S({"chords.dictate": ["lctrl", "lwin"], "chords.solo_dictate": "f9"})) == "F9"
    assert talk_keys(S({"chords.dictate": ["lctrl", "lwin"], "chords.solo_dictate": "nonsense"})) == "Ctrl+Win"
