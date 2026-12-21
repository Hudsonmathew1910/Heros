/* The HaggLab page: parts appear while you scroll, and the Heros chat plays once.
   Loaded in the head, so the parts are hidden before the first paint. Without this script everything
   simply shows. The movement itself is in hagglab.css (.lab-anim); a visitor whose system asks for less motion gets fades only. */
(function () {
  "use strict";
  var root = document.documentElement;
  var moves = "IntersectionObserver" in window;
  if (moves) root.classList.add("lab-anim");

  // Shows the chat one step at a time: question, typing dots, answer word by word.
  function play(chat) {
    var wait = 500;
    chat.querySelectorAll(".lab-chat-body p").forEach(function (p) {
      if (p.classList.contains("asks")) {
        setTimeout(function () { p.classList.add("in"); }, wait);
        wait += 550;
        return;
      }
      setTimeout(function () { p.classList.add("typing"); }, wait);
      wait += 950;
      setTimeout(function () { p.classList.remove("typing"); p.classList.add("in"); }, wait);
      wait += p.children.length * 45 + 700;
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    var nav = document.querySelector(".nav");
    function onScroll() { nav.classList.toggle("scrolled", window.scrollY > 8); }
    window.addEventListener("scroll", onScroll, { passive: true });
    onScroll();
    if (!moves) return;

    document.querySelectorAll(".lab-chat-body .says").forEach(function (p) {
      var words = p.textContent.trim().split(/\s+/);
      p.textContent = "";
      words.forEach(function (word, i) {
        var span = document.createElement("span");
        span.textContent = word;
        span.style.setProperty("--i", i);
        p.append(span, " ");
      });
    });

    // Parts and steps come one after the other
    document.querySelectorAll(".lab-tree, .lab-steps").forEach(function (list) {
      Array.prototype.forEach.call(list.children, function (row, i) { row.style.setProperty("--i", Math.min(i, 6)); });
    });

    var seen = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (!entry.isIntersecting) return;
        seen.unobserve(entry.target);
        entry.target.classList.add("in");
        if (entry.target.classList.contains("lab-stage")) play(entry.target);
      });
    }, { rootMargin: "0px 0px -50px 0px" });
    document.querySelectorAll(".lab-stage, main h2, .lab-grid li, .lab-main, .lab-tree, .lab-side, .lab-steps, .lab-mail").forEach(function (part) { seen.observe(part); });
  });
})();
