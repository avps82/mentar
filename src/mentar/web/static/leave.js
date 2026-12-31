// A page brought back with the Back button must not still hold what a grown-up typed.
window.addEventListener("pagehide", function () {
    document.querySelectorAll("input[type=password]").forEach(function (box) { box.value = ""; });
});
window.addEventListener("pageshow", function (event) {
    if (event.persisted) window.location.reload();
});
