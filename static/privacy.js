"use strict";
// Privacy page: shows the contact address and the right way back. Kept in a file so the page works with a strict CSP.
fetch("/api/auth/me").then((r) => r.json()).then((me) => {
  if (me.contact) {
    const line = document.getElementById("contact-line");
    line.textContent = "Questions or requests: ";
    const a = document.createElement("a");
    a.href = "mailto:" + me.contact; a.textContent = me.contact; line.append(a, ".");
  }
  if (me.consent_required && !me.consent) {
    const b = document.getElementById("back"); b.href = "/welcome"; b.textContent = "Back to accept or decline";
  }
}).catch(() => {});
