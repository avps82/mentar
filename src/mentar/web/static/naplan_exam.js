/* Countdown and "still here" signal for a practice test. The server owns the clock: this
 * only shows it, saves the current answer when it runs out, and works without any of it. */
(function () {
  // Dictation on a computer with no speech engine: the browser's own LOCAL voice reads the
  // words, asked for only when the button is pressed.
  var sayButton = document.getElementById("naplan-say");
  if (sayButton && sayButton.dataset.words) {
    var synth = window.speechSynthesis;
    if (synth) synth.getVoices();
    var localVoice = function () {
      return synth.getVoices().filter(function (v) {
        return v.localService && /^en/i.test(v.lang);
      })[0];
    };
    // Chrome lists its voices a moment after the page loads: a quick click must wait for
    // them rather than do nothing.
    var withVoice = function (then) {
      if (localVoice()) { then(localVoice()); return; }
      var done = false;
      var finish = function () {
        if (done) return;
        done = true;
        synth.removeEventListener("voiceschanged", finish);
        if (localVoice()) then(localVoice());
      };
      synth.addEventListener("voiceschanged", finish);
      setTimeout(finish, 3000);
    };
    sayButton.addEventListener("click", function () {
      fetch(sayButton.dataset.words, {method: "POST"})
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          if (!d || !synth) return;
          // never a network voice; the message on the page says what to do
          withVoice(function (voice) {
            var u = new SpeechSynthesisUtterance(d.say);
            u.voice = voice; u.lang = voice.lang; u.rate = 0.85;
            synth.cancel();
            synth.speak(u);
          });
        });
    });
  }

  // Writing is saved as the child types, so a closed window loses at most a few seconds.
  // Pausing sends what is on screen along with the PIN, so it is saved and checked too.
  var pauseForm = document.getElementById("naplan-pause");
  var answerForm = document.getElementById("naplan-form");
  if (pauseForm && answerForm) {
    pauseForm.addEventListener("submit", function (e) {
      // with no PIN asked for, one stray click must not end the test
      if (e.submitter && e.submitter.value === "stop" && !pauseForm.querySelector("[name=parent_pin]") &&
          !window.confirm("Stop the test? It cannot be restarted.")) { e.preventDefault(); return; }
      new FormData(answerForm).forEach(function (value, name) {
        if (name === "go" || name === "q" || name === "at") return;
        var copy = document.createElement("input");
        copy.type = "hidden";
        copy.name = name;
        copy.value = value;
        pauseForm.appendChild(copy);
      });
    });
  }

  var writing = document.getElementById("naplan-writing");
  if (writing) {
    var sent = writing.value, note = document.getElementById("naplan-saved"), busy = false;
    // this window, and how many saves it has sent: its page-leave save may arrive before or
    // after the one still on its way, and the newer words must win either way
    var win = Math.random().toString(36).slice(2) + Date.now().toString(36), seq = 0;
    function saveBody() {
      var body = new URLSearchParams(new FormData(writing.form));
      body.set("autosave", "1");
      body.set("win", win);
      body.set("seq", String(++seq));
      return body;
    }
    setInterval(function () {
      // one save at a time: a slow one must not land after, and over, a newer one
      if (busy || writing.value === sent) return;
      var value = writing.value;
      busy = true;
      fetch(writing.form.action, {method: "POST", body: saveBody()})
        .then(function (r) {
          // a safety freeze answers with its own page: go there
          if (r.redirected && /\/frozen$/.test(r.url)) { window.location.href = r.url; return null; }
          return r.ok ? r.json() : Promise.reject(new Error("not saved"));
        })
        .then(function (d) {
          if (!d) return;
          if (d.saved) {
            sent = value;
            document.getElementById("naplan-rev").value = d.rev;
            note.textContent = "Saved.";
          } else {
            note.textContent = d.elsewhere
              ? "This writing is open in another window. Reload this page before you carry on."
              : "Not saved: the time may be up.";
          }
        })
        .catch(function () { note.textContent = "Not saved yet: will try again."; })
        .then(function () { busy = false; });
    }, 10000);
    // Leaving the page another way (a link, closing the tab): send what is not saved yet.
    writing.form.addEventListener("submit", function () { sent = writing.value; });
    window.addEventListener("pagehide", function () {
      if (writing.value !== sent && navigator.sendBeacon) {
        navigator.sendBeacon(writing.form.action, saveBody());
      }
    });
  }

  // Put-in-order: drag the rows, or move them with the arrow buttons. The drop-downs stay
  // as the answer (and as the way to do it without a script).
  Array.prototype.forEach.call(document.querySelectorAll(".exam-order"), function (list) {
    var rows = Array.prototype.slice.call(list.querySelectorAll("label"));
    var dragged = null;
    function place(row) { return parseInt(row.querySelector("select").value, 10) || 99; }
    // the rows in the order the drop-downs say (a child may have used those first)
    function tidy() {
      Array.prototype.slice.call(list.querySelectorAll("label"))
        .sort(function (a, b) { return place(a) - place(b); })
        .forEach(function (r) { list.appendChild(r); });
    }
    tidy();
    function number() {
      Array.prototype.forEach.call(list.querySelectorAll("label"), function (row, i) {
        row.querySelector("select").value = String(i + 1);
      });
    }
    function move(row, step, button) {
      tidy();
      var all = Array.prototype.slice.call(list.querySelectorAll("label"));
      var to = all.indexOf(row) + step;
      if (to < 0 || to >= all.length) return;
      list.insertBefore(row, step < 0 ? all[to] : all[to].nextSibling);
      number();
      button.focus();  // moving the row takes the focus away: give it back for the next press
    }
    rows.forEach(function (row) {
      row.draggable = true;
      row.addEventListener("dragstart", function (e) { dragged = row; e.dataTransfer.setData("text/plain", ""); });
      row.addEventListener("dragover", function (e) { e.preventDefault(); });
      row.addEventListener("drop", function (e) {
        e.preventDefault();
        if (!dragged || dragged === row) return;
        tidy();
        var all = Array.prototype.slice.call(list.querySelectorAll("label"));
        list.insertBefore(dragged, all.indexOf(dragged) < all.indexOf(row) ? row.nextSibling : row);
        number();
      });
      var value = row.querySelector(".exam-value").textContent;
      [["↑", -1, "Move " + value + " up"], ["↓", 1, "Move " + value + " down"]].forEach(function (spec) {
        var b = document.createElement("button");
        b.type = "button"; b.textContent = spec[0]; b.className = "exam-btn";
        b.setAttribute("aria-label", spec[2]);
        b.addEventListener("click", function (e) { e.preventDefault(); move(row, spec[1], b); });
        row.appendChild(b);
      });
    });
  });

  var box = document.getElementById("naplan-timer");
  if (!box) return;
  var left = parseInt(box.dataset.left, 10);
  var clock = document.getElementById("naplan-clock");
  var say = document.getElementById("naplan-announce");
  var form = document.getElementById("naplan-form");
  var toggle = document.getElementById("naplan-clock-toggle");

  toggle.hidden = false;
  toggle.addEventListener("click", function () {
    clock.hidden = !clock.hidden;
    toggle.textContent = clock.hidden ? "Show clock" : "Hide clock";
  });

  function show() {
    var s = left % 60;
    clock.textContent = Math.floor(left / 60) + ":" + (s < 10 ? "0" : "") + s;
  }

  if (left <= 0) {
    // the server allows a few seconds of grace before it ends the part
    setTimeout(function () { window.location.reload(); }, 4000);
    return;
  }
  var timer = setInterval(function () {
    left -= 1;
    show();
    if (left === 600 || left === 300 || left === 60) say.textContent = left / 60 + " minutes left";
    if (left <= 0) {
      clearInterval(timer);
      // send what is on screen now, while it still counts
      if (form && form.elements.uid) form.submit();
      else window.location.reload();
    }
  }, 1000);

  // Paused in another window: send what is typed here first, so it is safety-checked. As an
  // automatic save, it never overwrites a newer answer. (Writing sends its own on leaving.)
  function leaveForPause() {
    function reload() { window.location.reload(); }
    if (!form || !form.elements.uid || document.getElementById("naplan-writing")) { reload(); return; }
    var body = new URLSearchParams(new FormData(form));
    body.set("autosave", "1");
    fetch(form.action, {method: "POST", body: body})
      .then(function (r) {
        if (r.redirected && /\/frozen$/.test(r.url)) window.location.href = r.url;
        else reload();
      })
      .catch(reload);
  }

  function beat() {
    fetch(box.dataset.beat, {method: "POST"})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (d && d.screen === "paused") { leaveForPause(); return; }  // paused elsewhere
        if (d && typeof d.seconds_left === "number") left = d.seconds_left;
      })
      .catch(function () { /* offline for a moment: the next one will do */ });
  }
  beat();
  setInterval(beat, 20000);
})();
