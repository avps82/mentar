"""Screens for exam mode (NAPLAN-style practice tests). The rules are in mentar.naplan.

No model is called anywhere here: questions are generated or authored, and marking is
deterministic. Text a child types still goes through the safety check, like any other turn.
The answer key never reaches the browser.
"""

from __future__ import annotations

import json
import random
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from flask import Blueprint, Response, abort, jsonify, redirect, render_template, request, url_for

from mentar.db.store import LearnerStore
from mentar.naplan import constants as C
from mentar.naplan import screening
from mentar.naplan.results import NOTICE, compute_result, pause_summary
from mentar.naplan.session import ExamError, ExamSession
from mentar.naplan.special import MARKING_GUIDE
from mentar.web import speech


@dataclass
class Hooks:
    learner_uuid: Callable[[], str]             # this browser's child, creating the cookie id
    learner_id: Callable[[str], int]            # ...and its database row
    store: Callable[[], LearnerStore]
    screen: Callable[[str, str], bool]          # safety-check typed text; True = now frozen
    available: Callable[[], list[tuple[int, str]]]  # (year, domain) packs the family turned on
    parent_pin_error: Callable[[], str]         # "" when the posted parent PIN is right
    on_this_computer: Callable[[], bool]        # False for another device on the network


def _now() -> datetime:
    return datetime.now(UTC)


def _at(state: dict) -> str:
    """Which set a form was shown for, so a second POST of it (double click, old tab) is spotted."""
    return f"{state['section']}:{state['stage']}"


def _local(stamp: str) -> str:
    """The database stores UTC; a family reads the clock on their own wall (the app runs on
    the family's computer, so its local time is theirs). An unreadable stamp is shown as it is."""
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except (AttributeError, ValueError):
        return str(stamp)


def _title(year: int, domain: str) -> str:
    name = "Conventions of language" if domain == "conventions" else domain.capitalize()
    return f"{name} — Year {year}"


def pause_open_exams(store: LearnerStore, learner_id: int) -> None:
    """A safety freeze raised anywhere (a lesson in another tab, too) stops every unfinished
    test's clock; resume() gives the time back once a grown-up releases it."""
    for row in store.list_exams(learner_id):
        if row["status"] != "in_progress":
            continue
        for _ in range(3):
            exam = ExamSession(json.loads(row["state_json"]))
            if exam.state["interrupted"] or exam.screen == "finished":
                break
            exam.interrupt(_now())
            if store.save_exam(row["id"], row["version"], json.dumps(exam.state), exam.state["status"]):
                break
            fresh = store.get_exam(row["id"], learner_id)
            if fresh is None:
                break
            row = fresh


def create_blueprint(hooks: Hooks) -> Blueprint:
    bp = Blueprint("naplan", __name__)

    def child() -> tuple[str, int]:
        who = hooks.learner_uuid()
        return who, hooks.learner_id(who)

    def load(exam_id: str, learner: int):
        row = hooks.store().get_exam(exam_id, learner)
        if row is None:
            abort(404)
        return row, ExamSession(json.loads(row["state_json"]))

    def mutate(exam_id: str, learner: int, change) -> ExamSession:
        """Read, apply, save only if nobody else saved in between; try again if they did."""
        for _ in range(3):
            row, exam = load(exam_id, learner)
            before = json.dumps(exam.state)
            try:
                change(exam)
            except RuntimeError:  # assembly ran out of questions: nothing was saved
                abort(Response("This practice test cannot go on. Please ask a grown-up to start "
                               "a different one.", 503, mimetype="text/plain"))
            after = json.dumps(exam.state)
            if after == before:
                return exam
            result = None
            if exam.screen == "finished" and not row["result_json"]:
                result = json.dumps(compute_result(exam.state))
            if hooks.store().save_exam(exam_id, row["version"], after, exam.state["status"], result):
                return exam
        abort(409)

    def credit_closed_window(exam: ExamSession, now: datetime) -> None:
        """As beat() does: time lost to a closed window comes back before the deadline is applied.
        Only once the page has been beating, so a page that never beats cannot earn time."""
        if exam.state["heartbeat"]:
            exam.heartbeat(now)

    def settle(exam: ExamSession) -> None:
        now = _now()
        exam.resume(now)  # a released safety freeze: its time is given back
        credit_closed_window(exam, now)  # before tick
        exam.tick(now)

    @bp.get("/naplan")
    def hub():
        _who, learner = child()
        attempts = [
            {"id": r["id"], "title": _title(r["year"], r["domain"]), "status": r["status"],
             "started": _local(r["started_at"])[:10]}
            for r in hooks.store().list_exams(learner)
        ]
        tests = [{"year": y, "domain": d, "title": _title(y, d)} for y, d in hooks.available()]
        return render_template("naplan/hub.html", tests=tests, attempts=attempts)

    @bp.post("/naplan/new")
    def new():
        _who, learner = child()
        try:
            year, domain = int(request.form.get("year", "")), request.form.get("domain", "")
        except ValueError:
            abort(400)
        if (year, domain) not in hooks.available():
            abort(404)
        for row in hooks.store().list_exams(learner):  # one open test of each kind
            if row["status"] == "in_progress" and (row["year"], row["domain"]) == (year, domain):
                return redirect(url_for("naplan.page", exam_id=row["id"]))
        exam = ExamSession.new(year, domain, random.SystemRandom().randrange(2**31), _now())
        exam_id = uuid.uuid4().hex
        if not hooks.store().create_exam(exam_id, learner, year, domain, json.dumps(exam.state)):
            # another request opened one between the check above and here: use that one
            exam_id = next(r["id"] for r in hooks.store().list_exams(learner)
                           if r["status"] == "in_progress" and (r["year"], r["domain"]) == (year, domain))
        return redirect(url_for("naplan.page", exam_id=exam_id))

    @bp.get("/naplan/<exam_id>")
    def page(exam_id: str):
        _who, learner = child()
        exam = mutate(exam_id, learner, settle)
        state = exam.state
        view = {
            "exam_id": exam_id, "title": _title(state["year"], state["domain"]), "screen": exam.screen,
            "year": state["year"], "domain": state["domain"], "kind": exam.section["kind"],
            "minutes": exam.section["minutes"], "seconds_left": exam.seconds_left(_now()),
            "sections": [s["minutes"] for s in state["sections"]],
            "pin_problem": request.args.get("pin", ""),
        }
        if exam.paused and exam.screen in ("testlet", "section_end"):
            view["screen"] = "paused"  # no questions on the page while the clock is stopped
            try:  # back to the question the child was on when it carries on
                view["resume_q"] = max(int(request.args.get("q", 0)), 0)
            except ValueError:
                view["resume_q"] = 0
        elif exam.screen in ("testlet", "section_end"):
            items = exam.items()
            marks = [exam.response(i.uid) for i in items]
            try:
                index = min(max(int(request.args.get("q", 0)), 0), len(items) - 1)
            except ValueError:
                index = 0
            item = items[index]
            stages = 1 if exam.section["kind"] in C.SINGLE_STAGE else C.STAGES
            view.update(
                index=index, at=_at(state),
                nav=[{"answered": bool(m["response"]), "flagged": m["flagged"]} for m in marks],
                unanswered=sum(not m["response"] for m in marks), flagged=sum(m["flagged"] for m in marks),
                # everything the browser may see about a question -- the key is not in it
                item={"uid": item.uid, "kind": item.kind, "stem": item.stem, "choices": item.choices,
                      "passage_title": item.passage_title, "passage": item.passage,
                      "visual": item.visual},
                server_voice=speech.engine() is not None,
                response=marks[index]["response"], flag=marks[index]["flagged"], rev=marks[index].get("rev", 0),
                last_stage=state["stage"] >= stages or bool(state.get("checking")),
                more_sections=state["section"] + 1 < len(state["sections"]),
            )
        if exam.screen == "finished":
            responses = state["responses"].values()
            view.update(answered=sum(bool(r["response"]) for r in responses),
                        total=sum(len(t["items"]) for s in state["sections"] for t in s["testlets"]),
                        timed_out=state["status"] == "timed_out")
        return render_template("naplan/exam.html", **view)

    def dictation_item(exam_id: str, uid: str):
        """An open dictation question of this child's test, or 404."""
        _who, learner = child()
        _row, exam = load(exam_id, learner)
        if exam.screen not in ("testlet", "section_end") or exam.paused:
            abort(404)
        item = next((i for i in exam.items() if i.uid == uid and i.say), None)
        if item is None:
            abort(404)
        return item

    @bp.get("/naplan/<exam_id>/say/<uid>")
    def say(exam_id: str, uid: str):
        """The word, spoken on this computer: the spelling never reaches the page."""
        audio = speech.synthesize(dictation_item(exam_id, uid).say)
        if audio is None:
            abort(404)
        return Response(audio, mimetype="audio/wav", headers={"Cache-Control": "no-store"})

    @bp.post("/naplan/<exam_id>/words/<uid>")
    def words(exam_id: str, uid: str):
        """Only for a computer with no speech engine: the browser's own local voice reads
        the words, fetched when the child presses the button and never part of the page."""
        item = dictation_item(exam_id, uid)
        if speech.engine() is not None:
            abort(404)
        return jsonify(say=item.say)

    @bp.post("/naplan/<exam_id>/act")
    def act(exam_id: str):
        who, learner = child()
        _row, current = load(exam_id, learner)  # 404 before anything else
        uid = request.form.get("uid", "")
        response = request.form.get("response", "").strip()
        flagged = request.form.get("flag") == "1"
        go = request.form.get("go", "")
        autosave = request.form.get("autosave") == "1"  # a field, so a page-leave beacon can send it too
        try:
            rev = int(request.form.get("rev", 0))
            seq = int(request.form.get("seq", 0))
        except ValueError:
            rev = seq = 0
        # which open window sent an automatic save, and its count of them: a page-leave beacon
        # can overtake (or be overtaken by) that window's own save still on its way
        win = request.form.get("win", "")[:40] if autosave else ""
        # Put-in-order sends one place per value; keep them as "2,1,4,3" (0 = not chosen).
        places = [request.form.get(f"pos{n}", "") for n in range(8) if f"pos{n}" in request.form]
        if places:
            response = "" if not any(places) else ",".join(p or "0" for p in places)
        # Typed words are screened whatever happens to them as an answer (late, stale page,
        # finished test, a freeze raised in another tab). Writing is posted again and again
        # while it is typed: only what is new is read, and nothing is counted twice.
        todo = screening.pending(response, set(current.state.get("screened", [])),
                                 set(current.state.get("told", [])))
        frozen = False
        for text in todo.texts or [""]:  # "" still asks whether this child is frozen
            # every part is read, even after one froze: the grown-up is told of each
            frozen = hooks.screen(who, text) or frozen

        def note(exam: ExamSession) -> None:
            """Only once the check has run: the lines read, and the matches the parent was told of."""
            st = exam.state
            st["screened"] = sorted(set(st.get("screened", [])) | todo.lines)
            st["told"] = sorted(set(st.get("told", [])) | todo.told)

        if frozen:
            def stop(exam: ExamSession) -> None:
                note(exam)
                now = _now()
                # a stale window posting into a paused test: screened above, not an answer
                paused = exam.paused
                late = paused is not None and now > datetime.fromisoformat(paused) + timedelta(
                    seconds=C.GRACE_SECONDS)
                exam.interrupt(now)
                # Keep what was written (the clock stopped when the freeze began). It was
                # read above; the parent sees it with the test.
                if uid and exam.screen == "testlet" and exam.state["interrupted"] and not late:
                    try:
                        exam.answer(uid, response, flagged, datetime.fromisoformat(exam.state["interrupted"]))
                    except ExamError:
                        pass
            mutate(exam_id, learner, stop)
            return redirect(url_for("frozen"))
        try:
            index = int(request.form.get("q", 0))
        except ValueError:
            index = 0
        target = {"q": index}
        # Pause and resume are the grown-up's. Checked here, after what was typed has
        # been screened and whether or not the PIN turns out to be right.
        pin_problem = ""
        if go in ("pause", "unpause", "stop"):
            pin_problem = hooks.parent_pin_error()

        def change(exam: ExamSession) -> None:
            note(exam)
            now = _now()
            exam.resume(now)
            credit_closed_window(exam, now)
            # an automatic save from a window that is behind must not overwrite newer writing;
            # a button the child presses always wins
            stored = exam.response(uid)
            same = bool(win) and stored.get("win") == win
            target["elsewhere"] = autosave and not same and stored.get("rev", 0) != rev
            older = same and seq <= stored.get("seq", 0)  # this window already saved newer words
            if uid and exam.screen == "testlet" and not target["elsewhere"] and not older:
                try:
                    exam.answer(uid, response, flagged, now)
                    if win:
                        exam.state["responses"][uid].update(win=win, seq=seq)
                    target["saved"] = True
                except ExamError:
                    pass  # time up or a stale page: the screen below says where we are
            if exam.tick(now):
                target["q"] = 0
                if go != "stop" or pin_problem:  # a stop still ends the part that began
                    return
            try:
                if go in ("pause", "unpause", "stop"):
                    if not pin_problem:
                        {"pause": exam.pause, "unpause": exam.unpause, "stop": exam.stop}[go](now)
                    return
                if exam.paused:
                    return
                if go == "start":
                    exam.start(now)
                elif go == "begin":
                    exam.begin_section(now)
                    target["q"] = 0
                elif go == "advance":
                    if request.form.get("at", _at(exam.state)) != _at(exam.state):
                        return  # this set was already left: do not move on again
                    before = len(exam.items())
                    exam.advance_or_end(now)
                    target["q"] = before if exam.screen == "testlet" else index
                elif go == "back":
                    exam.go_back(now)
                    target["q"] = 0
                elif go == "finish_section":
                    exam.finish_section(now)
                    target["q"] = 0
                elif go == "next":
                    target["q"] = index + 1
                elif go == "prev":
                    target["q"] = index - 1
                elif go.startswith("q:"):
                    target["q"] = int(go[2:])
            except (ExamError, ValueError):
                pass

        exam = mutate(exam_id, learner, change)
        if autosave:  # the page is told the truth: kept, or not (time up, or another window)
            return jsonify(saved=target.get("saved", False), rev=exam.response(uid).get("rev", 0),
                           elsewhere=target.get("elsewhere", False))
        return redirect(url_for("naplan.page", exam_id=exam_id, q=max(target["q"], 0),
                                pin=pin_problem or None))

    @bp.post("/naplan/<exam_id>/beat")
    def beat(exam_id: str):
        _who, learner = child()

        def change(exam: ExamSession) -> None:
            now = _now()
            exam.resume(now)
            exam.heartbeat(now)  # before tick: a closed window is given its time back first
            exam.tick(now)

        exam = mutate(exam_id, learner, change)
        return jsonify(screen="paused" if exam.paused else exam.screen,
                       seconds_left=exam.seconds_left(_now()))

    @bp.get("/parent/naplan")
    def parent():
        rows = []
        # other children's tests and writing are for the computer running Mentar only
        for r in hooks.store().list_exams(None if hooks.on_this_computer() else child()[1]):
            result = json.loads(r["result_json"]) if r["result_json"] else None
            if result is None and r["domain"] == "writing":
                # Not finished (still open, closed, or stopped by a safety freeze): what is
                # written so far is still the child's work, and may matter to the grown-up.
                result = compute_result(json.loads(r["state_json"]))
            # pauses are shown while a test is still open, too, and so is one going on now
            open_pauses = pause_summary(json.loads(r["state_json"])) if result is None else None
            rows.append({"open_pauses": open_pauses, "title": _title(r["year"], r["domain"]), "status": r["status"],
                         "started": _local(r["started_at"]), "result": result})
        return render_template("naplan/parent.html", rows=rows, notice=NOTICE, guide=MARKING_GUIDE)

    return bp
