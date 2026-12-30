/* The on-screen calculator for the calculator part. No eval: the keys build a list of
 * tokens that is worked out with the usual order of operations. Like a desk calculator it
 * shows at most 12 figures and never an "e" number, and a new number after "=" starts
 * a new sum. Keys on the keyboard work too while the calculator has the focus. */
(function () {
  var panel = document.getElementById("naplan-calc");
  if (!panel) return;
  var screen = document.getElementById("calc-screen");
  var text = "", answered = false;

  var PRECEDENCE = {"+": 1, "−": 1, "×": 2, "÷": 2, "neg": 3, "√": 4};
  var IS_NUMBER = /^[\d.]/;

  function tokens(s) {
    var out = s.match(/\d+\.?\d*|\.\d+|[+−×÷()√²]/g) || [];
    if (out.join("") !== s) throw new Error("bad");
    return out;
  }

  function apply(op, stack) {
    if (op === "(") throw new Error("bad"); // a bracket never closed
    if (op === "neg" || op === "√") {
      var a = stack.pop();
      if (a === undefined || (op === "√" && a < 0)) throw new Error("bad");
      stack.push(op === "neg" ? -a : Math.sqrt(a));
      return;
    }
    var y = stack.pop(), x = stack.pop();
    if (x === undefined || y === undefined || (op === "÷" && y === 0)) throw new Error("bad");
    stack.push(op === "+" ? x + y : op === "−" ? x - y : op === "×" ? x * y : x / y);
  }

  function show(value) {
    var rounded = parseFloat(value.toPrecision(12)); // 0.1 + 0.2 reads 0.3
    if (Math.abs(rounded) >= 1e12) throw new Error("too big");
    var out = String(rounded);
    if (/e/.test(out)) out = rounded.toFixed(12).replace(/\.?0+$/, ""); // 1e-7 reads 0.0000001
    return out === "-0" ? "0" : out;
  }

  function evaluate(s) {
    var nums = [], ops = [], previous = null;
    function binary(t) {
      while (ops.length && ops[ops.length - 1] !== "(" && PRECEDENCE[ops[ops.length - 1]] >= PRECEDENCE[t]) {
        apply(ops.pop(), nums);
      }
      ops.push(t);
    }
    tokens(s).forEach(function (t) {
      // 2(3) and 2√9 mean times, as written on paper
      if ((t === "(" || t === "√") && previous !== null && (IS_NUMBER.test(previous) || previous === ")" || previous === "²")) {
        binary("×");
      }
      if (IS_NUMBER.test(t)) {
        if (previous !== null && (IS_NUMBER.test(previous) || previous === ")" || previous === "²")) throw new Error("bad");
        nums.push(parseFloat(t));
      } else if (t === "²") {
        if (previous === null || !(IS_NUMBER.test(previous) || previous === ")" || previous === "²")) throw new Error("bad");
        nums.push(Math.pow(nums.pop(), 2));
      } else if (t === "(" || t === "√") ops.push(t);
      else if (t === ")") {
        while (ops.length && ops[ops.length - 1] !== "(") apply(ops.pop(), nums);
        if (ops.pop() !== "(") throw new Error("bad");
      } else if (t === "−" && (previous === null || /[+−×÷(√]/.test(previous))) ops.push("neg");
      else binary(t);
      previous = t;
    });
    while (ops.length) apply(ops.pop(), nums);
    if (nums.length !== 1 || !isFinite(nums[0])) throw new Error("bad");
    return show(nums[0]);
  }

  function press(key) {
    if (key === "C") text = "";
    else if (key === "⌫") text = answered ? "" : text.slice(0, -1);
    else if (key === "=") {
      if (!text) { screen.textContent = "0"; return; }
      try { text = evaluate(text).replace(/-/g, "−"); }
      catch (e) {
        screen.textContent = e.message === "too big" ? "Too big" : "Error";
        text = ""; answered = false; return;
      }
      answered = true;
      screen.textContent = text;
      return;
    } else {
      var symbol = key === "x²" ? "²" : key;
      if (answered && /^[\d.(√]$/.test(symbol)) text = ""; // a new sum
      if (text.length < 40) text += symbol;
    }
    answered = false;
    screen.textContent = text || "0";
  }

  panel.addEventListener("click", function (event) {
    var key = event.target.getAttribute && event.target.getAttribute("data-key");
    if (key) press(key);
  });

  var KEYBOARD = {"*": "×", "x": "×", "/": "÷", "-": "−", "Enter": "=", "Backspace": "⌫",
                  "Escape": "C", "Delete": "C", "^": "x²"};
  panel.addEventListener("keydown", function (event) {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key === "Enter" && event.target.tagName === "SUMMARY") return; // opens and closes it
    var key = KEYBOARD[event.key] || event.key; // Enter is "=", even on a focused key
    if (!/^([\d.+()=⌫C]|[−×÷]|x²)$/.test(key)) return;
    event.preventDefault();
    press(key);
  });
  window.MentarCalc = {evaluate: evaluate, press: press}; // test seam
})();
