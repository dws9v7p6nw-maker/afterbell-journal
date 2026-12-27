// Puts the chosen colours on the page before it is drawn (see src/ui/look.tsx). Nothing chosen: Classic (TradingView's dark
// colours). "current" is the look written in looks.css without a data-look.
var look = null, mode = null;
try {
  look = localStorage.getItem("journal-look"); mode = localStorage.getItem("journal-mode");
} catch (e) { /* storage is blocked: the usual colours */ }
if (look !== "current") document.documentElement.dataset.look = look || "classic";
if (mode === "light" || mode === "dark") document.documentElement.dataset.mode = mode;
