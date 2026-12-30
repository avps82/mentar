"""The exam as a state machine over a JSON-safe dict, with the clock passed in.

No Flask, no database: every method takes `now` (timezone-aware) and changes `self.state`,
which the web layer stores as it is. Screens: intro -> section_intro -> testlet (stage 1..3)
-> section_end -> next section_intro ... -> finished.

The rules that make it a test rather than practice live here: deadlines are the server's,
late answers are refused, a section left is locked, routing uses the answers as they were
when the child moved on, and only a grown-up can pause (the web layer checks the PIN).
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta

from mentar.naplan import constants as C
from mentar.naplan.assembly import build_testlet
from mentar.naplan.items import ExamItem, score


class ExamError(Exception):
    """The request does not fit the current screen (stale page, locked section, time up)."""


def _iso(t: datetime) -> str:
    return t.isoformat()


def _time(s: str) -> datetime:
    return datetime.fromisoformat(s)


def _section_kinds(domain: str, year: int) -> list[str]:
    if domain == "numeracy" and year >= 7:
        return ["noncalc", "calc"]
    if domain == "conventions":
        return ["spelling", "grammar"]
    return [domain]


def next_code(stage: int, code: str, fraction: float) -> str:
    return next(nxt for minimum, nxt in C.ROUTING[(stage, code)] if fraction >= minimum)


class ExamSession:
    def __init__(self, state: dict):
        self.state = state

    @classmethod
    def new(cls, year: int, domain: str, seed: int, now: datetime) -> ExamSession:
        if year not in C.YEARS or domain not in C.DOMAINS:
            raise ExamError(f"no practice test for Year {year} {domain}")
        return cls({
            "year": year, "domain": domain, "seed": seed, "screen": "intro", "status": "in_progress",
            "section": 0, "stage": 0, "responses": {}, "seen": [], "started": _iso(now), "ended": None,
            "heartbeat": None, "credit_used": 0, "interrupted": None,
            "sections": [{"kind": k, "minutes": C.MINUTES[(k, year)], "deadline": None,
                          "locked": False, "testlets": []} for k in _section_kinds(domain, year)],
        })

    # ── views ────────────────────────────────────────────────────────────────
    @property
    def section(self) -> dict:
        return self.state["sections"][self.state["section"]]

    @property
    def screen(self) -> str:
        return self.state["screen"]

    def items(self) -> list[ExamItem]:
        """Every question the child can still see: all testlets of the current section."""
        return [ExamItem.from_dict(d) for t in self.section["testlets"] for d in t["items"]]

    def response(self, uid: str) -> dict:
        return self.state["responses"].get(uid, {"response": "", "flagged": False})

    @property
    def paused(self) -> str | None:
        """When a grown-up paused the test, or None."""
        return self.state.get("paused")

    def seconds_left(self, now: datetime) -> int | None:
        deadline = self.section["deadline"]
        if deadline is None or self.screen == "finished":
            return None
        if self.paused:
            now = _time(self.paused)
        return max(0, int((_time(deadline) - now).total_seconds()))

    # ── moving ───────────────────────────────────────────────────────────────
    def _need(self, *screens: str) -> None:
        if self.screen not in screens:
            raise ExamError(f"not possible on the {self.screen} screen")

    def _add_testlet(self, code: str) -> None:
        st = self.state
        number = st["section"] * C.STAGES + st["stage"]
        rng = random.Random(f"{st['seed']}:{number}")
        seen = set(st["seen"])
        items = build_testlet(self.section["kind"], st["year"], code, rng, seen, f"q{number}", stage=st["stage"])
        st["seen"] = sorted(seen)
        self.section["testlets"].append(
            {"code": code, "items": [i.to_dict() for i in items], "routed_fraction": None})

    def start(self, now: datetime) -> None:
        self._need("intro")
        self.state["screen"] = "section_intro"

    def begin_section(self, now: datetime) -> None:
        self._need("section_intro")
        self.state["stage"] = 1
        self._add_testlet("A0" if self.section["kind"] == "noncalc" else "A")
        if self.section["kind"] == "grammar":  # conventions has one clock for both parts
            self.section["deadline"] = self.state["sections"][0]["deadline"]
        else:
            self.section["deadline"] = _iso(now + timedelta(minutes=self.section["minutes"]))
        self.state["screen"] = "testlet"
        # No clock ran on the intro screen: silence before this is not a closed window.
        self.state["heartbeat"] = None

    def _fraction(self) -> float:
        testlets = self.section["testlets"]
        chosen = [testlets[-1]]
        # The calculator part's first routing also counts the non-calculator part.
        if self.section["kind"] == "calc" and self.state["stage"] == 1:
            chosen = self.state["sections"][0]["testlets"] + chosen
        items = [ExamItem.from_dict(d) for t in chosen for d in t["items"]]
        right = sum(score(i, self.response(i.uid)["response"]) for i in items)
        return right / len(items)

    def advance(self, now: datetime) -> None:
        """Move on from this stage (route to the next testlet, or end the section)."""
        self._need("testlet")
        stages = 1 if self.section["kind"] in C.SINGLE_STAGE else C.STAGES
        current = self.section["testlets"][-1]
        if self.state["stage"] >= stages:
            self.state["screen"] = "section_end"
            return
        fraction = self._fraction()
        current["routed_fraction"] = round(fraction, 4)
        code = next_code(self.state["stage"], current["code"], fraction)
        self.state["stage"] += 1
        self._add_testlet(code)

    def go_back(self, now: datetime) -> None:
        """From the end-of-section screen, return to check answers (the section is still open)."""
        self._need("section_end")
        self.state["screen"] = "testlet"
        self.state["checking"] = True

    def finish_section(self, now: datetime) -> None:
        """Leave the section for good: it locks."""
        self._need("section_end")
        self.section["locked"] = True
        if self.state["section"] + 1 < len(self.state["sections"]):
            self.state["section"] += 1
            self.state["stage"] = 0
            self.state["screen"] = "section_intro"
            self.state["checking"] = False
            if self.section["kind"] == "grammar":  # the clock is already running: no start page
                self.begin_section(now)
        else:
            self._end("completed", now)

    def advance_or_end(self, now: datetime) -> None:
        """The child's "Next part" button, also used after going back to check."""
        if self.state.get("checking"):
            self._need("testlet")
            self.state["screen"] = "section_end"
        else:
            self.advance(now)

    def _end(self, status: str, now: datetime) -> None:
        self.state.update(screen="finished", status=status, ended=_iso(now))
        for s in self.state["sections"]:
            s["locked"] = True

    # ── answering and the clock ──────────────────────────────────────────────
    def answer(self, uid: str, response: str, flagged: bool, now: datetime) -> None:
        self._need("testlet")
        deadline = self.section["deadline"]
        # a pause does not move the deadline until it ends, so this holds while paused too
        if deadline and now > _time(deadline) + timedelta(seconds=C.GRACE_SECONDS):
            raise ExamError("time is up")
        # only what was already on its way when the pause began still counts
        if self.paused and now > _time(self.paused) + timedelta(seconds=C.GRACE_SECONDS):
            raise ExamError("the test is paused")
        item = next((d for t in self.section["testlets"] for d in t["items"] if d["uid"] == uid), None)
        if item is None:
            raise ExamError("that question is not open")
        limit = C.MAX_WRITING_CHARS if item["kind"] == "writing" else C.MAX_ANSWER_CHARS
        response = response.replace("\r\n", "\n").strip()[:limit]
        before = self.response(uid)
        rev = before.get("rev", 0) + (response != before["response"])
        self.state["responses"][uid] = {"response": response, "flagged": bool(flagged), "rev": rev}

    def tick(self, now: datetime) -> bool:
        """Apply an expired deadline. Call before anything else on every request."""
        if self.screen not in ("testlet", "section_end") or self.state["interrupted"] or self.paused:
            return False
        deadline = self.section["deadline"]
        if not deadline or now <= _time(deadline) + timedelta(seconds=C.GRACE_SECONDS):
            return False
        if self.section["kind"] == "noncalc":  # the calculator part starts by itself...
            # ...when the first part ran out, not when someone next looks: a child away
            # meanwhile comes back to the time a present child would have.
            start = _time(deadline) + timedelta(seconds=C.GRACE_SECONDS)
            beating = self.state["heartbeat"]
            self.section["locked"] = True
            self.state.update(section=self.state["section"] + 1, stage=0, screen="section_intro",
                              checking=False)
            self.begin_section(start)
            if beating:  # silence from here on is in this part, and is credited to it
                self.state["heartbeat"] = _iso(max(start, _time(beating)))
            self.tick(now)  # gone so long that this part has run out too
        else:
            self._end("timed_out", now)
        return True

    def _extend(self, seconds: float) -> None:
        if self.screen in ("testlet", "section_end") and self.section["deadline"]:
            # sections sharing one clock (conventions) move together
            shared = self.section["deadline"]
            for section in self.state["sections"]:
                if section["deadline"] == shared:
                    section["deadline"] = _iso(_time(shared) + timedelta(seconds=seconds))

    def heartbeat(self, now: datetime) -> None:
        """The page says it is still open. A long silence before this means the window was
        closed or the computer stopped: give that time back, up to a fixed total."""
        if self.screen not in ("testlet", "section_end") or self.paused:
            return  # no clock is running: nothing to give back, nothing to record
        last = self.state["heartbeat"]
        self.state["heartbeat"] = _iso(now)
        if last:
            gap = (now - _time(last)).total_seconds()
            if gap > C.CRASH_GAP_SECONDS:
                credit = min(gap - C.HEARTBEAT_SECONDS, C.MAX_CRASH_CREDIT_SECONDS - self.state["credit_used"])
                if credit > 0:
                    self.state["credit_used"] += credit
                    self._extend(credit)

    def pause(self, now: datetime) -> None:
        """A grown-up stops the clock (NAPLAN lets the supervisor do this)."""
        self._need("testlet", "section_end")
        if not self.paused and not self.state["interrupted"]:
            self.state["paused"] = _iso(now)

    def unpause(self, now: datetime) -> None:
        since = self.paused
        if not since:
            return
        seconds = max(0.0, (now - _time(since)).total_seconds())
        self._extend(seconds)
        self.state.setdefault("pauses", []).append({"at": since, "seconds": round(seconds)})
        self.state["paused"] = None
        self.state["heartbeat"] = None

    def stop(self, now: datetime) -> None:
        """A grown-up ends the test early. What was answered is marked; the rest counts
        as not answered, as when the time runs out."""
        if self.screen == "finished":
            return
        self.unpause(now)
        self.state["stopped"] = _iso(now)
        self._end("completed", now)

    def interrupt(self, now: datetime) -> None:
        """A safety freeze: stop the clock until the child is back."""
        self.unpause(now)  # one stopped clock at a time, or the overlap is given back twice
        if not self.state["interrupted"] and self.screen != "finished":
            self.state["interrupted"] = _iso(now)

    def resume(self, now: datetime) -> None:
        since = self.state["interrupted"]
        if since:
            self._extend((now - _time(since)).total_seconds())
            self.state["interrupted"] = None
            self.state["heartbeat"] = None
