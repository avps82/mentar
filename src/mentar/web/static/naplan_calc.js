/* The on-screen calculator for the calculator part. No eval: the keys build a list of
 * tokens that is worked out with the usual order of operations. */
(function () {
  var panel = document.getElementById("naplan-calc");
  if (!panel) return;
  var screen = document.getElementById("calc-screen");
  var text = "";

  var PRECEDENCE = {"+": 1, "−": 1, "×": 2, "÷": 2, "neg": 3, "√": 4};

  function tokens(s) {
    var out = s.match(/\d+\.?\d*|\.\d+|[+−×÷()√²]/g) || [];
    if (out.join("") !== s) throw new Error("bad");
    return out;
  }

  function apply(op, stack) {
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

  function evaluate(s) {
    var nums = [], ops = [], previous = null;
    tokens(s).forEach(function (t) {
      if (/^[\d.]/.test(t)) nums.push(parseFloat(t));
      else if (t === "²") nums.push(Math.pow(nums.pop(), 2));
      else if (t === "(" || t === "√") ops.push(t);
      else if (t === ")") {
        while (ops.length && ops[ops.length - 1] !== "(") apply(ops.pop(), nums);
        if (ops.pop() !== "(") throw new Error("bad");
      } else if (t === "−" && (previous === null || /[+−×÷(√]/.test(previous))) ops.push("neg");
      else {
        while (ops.length && ops[ops.length - 1] !== "(" && PRECEDENCE[ops[ops.length - 1]] >= PRECEDENCE[t]) {
          apply(ops.pop(), nums);
        }
        ops.push(t);
      }
      previous = t;
    });
    while (ops.length) apply(ops.pop(), nums);
    if (nums.length !== 1 || !isFinite(nums[0])) throw new Error("bad");
    return String(parseFloat(nums[0].toPrecision(12))); // 0.1 + 0.2 reads 0.3
  }

  function press(key) {
    if (key === "C") text = "";
    else if (key === "⌫") text = text.slice(0, -1);
    else if (key === "=") {
      try { text = evaluate(text).replace("-", "−"); }
      catch (e) { screen.textContent = "Error"; text = ""; return; }
    } else text += key === "x²" ? "²" : key;
    screen.textContent = text || "0";
  }

  panel.addEventListener("click", function (event) {
    var key = event.target.getAttribute && event.target.getAttribute("data-key");
    if (key) press(key);
  });
  window.MentarCalc = {evaluate: evaluate}; // test seam
})();
