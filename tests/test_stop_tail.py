"""The stop tail: a user stop keeps recording for recording.stop_tail_ms before the real stop."""
import time
from types import SimpleNamespace

from PySide6.QtCore import QCoreApplication

from myna.app import Session, Myna

APP = QCoreApplication.instance() or QCoreApplication([])


class Stub:
    _begin_stop = Myna._begin_stop
    _end_tail = Myna._end_tail
    on_action = Myna.on_action

    def __init__(self, tail_ms):
        self.s = SimpleNamespace(get=lambda k, d=None: tail_ms if k == "recording.stop_tail_ms" else d)
        self.calls = []
        self.sess = Session(sid="a", seq=0, mode="dictate", ctx=None, profile={}, language="en", t_tick=0, t_perf=0.0)
        self.sess.cap = object()
        self.session = self.sess

    def _sound(self, name):
        self.calls.append(("sound", name))

    def _stop(self, sess, t, perf, force_copy="", sound=True):
        self.calls.append(("stop", sess.sid, sound))
        self.session = None

    def _start(self, a):
        self.calls.append(("start",))


def pump(ms):
    end = time.perf_counter() + ms / 1000
    while time.perf_counter() < end:
        APP.processEvents()
        time.sleep(0.005)


def act(kind, seq=0):
    return SimpleNamespace(kind=kind, seq=seq, t=0, perf=0.0, mode="dictate")


def test_stop_waits_for_tail():
    st = Stub(80)
    st.on_action(act("stop"))
    assert st.calls == [("sound", "stop")]
    assert st.session is st.sess and st.sess.tailing
    st.on_action(act("stop"))  # a second stop during the tail does nothing extra
    pump(30)
    assert ("stop", "a", False) not in st.calls
    pump(120)
    assert st.calls[-1] == ("stop", "a", False)


def test_zero_tail_stops_at_once():
    st = Stub(0)
    st.on_action(act("stop"))
    assert st.calls == [("stop", "a", True)]


def test_new_press_during_tail_finishes_then_starts():
    st = Stub(5000)
    st.on_action(act("stop"))
    st.on_action(act("start", seq=1))
    assert st.calls[1:] == [("stop", "a", False), ("start",)]
    pump(50)
    assert st.calls.count(("stop", "a", False)) == 1
