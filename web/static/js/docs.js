// Pulse docs: copy buttons, YAML highlighting, sidebar scroll-spy.
(function () {
	"use strict";

	function escapeHtml(text) {
		return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
	}

	function highlightLine(line) {
		var safe = escapeHtml(line);
		// Full-line or trailing comment (comments in the examples never contain '#' inside values).
		var comment = "";
		var idx = safe.search(/(^|\s)#/);
		if (idx !== -1) {
			comment = safe.slice(idx);
			safe = safe.slice(0, idx);
			var lead = comment.match(/^\s*/)[0];
			comment = lead + '<span class="yaml-comment">' + comment.slice(lead.length) + "</span>";
		}
		safe = safe.replace(/^(\s*(?:-\s+)?)("[^"]+"|[A-Za-z_@][\w@ .-]*?)(:)(?=\s|$)/, function (_, indent, key, colon) {
			return indent + '<span class="yaml-key">' + key + "</span>" + colon;
		});
		safe = safe.replace(/(:\s+|\{\s*|-\s+|^\s+)(-?\d+)(?=\s*(,|\}|$))/g, function (_, pre, num) {
			return pre + '<span class="yaml-num">' + num + "</span>";
		});
		safe = safe.replace(/\b(true|false|null)\b/g, '<span class="yaml-str">$1</span>');
		return safe + comment;
	}

	document.querySelectorAll("pre.yaml-block code").forEach(function (code) {
		var raw = code.textContent.replace(/\n$/, "");
		code.dataset.raw = raw;
		code.innerHTML = raw.split("\n").map(highlightLine).join("\n");
	});

	function legacyCopy(text) {
		var area = document.createElement("textarea");
		area.value = text;
		area.setAttribute("readonly", "");
		area.style.position = "fixed";
		area.style.opacity = "0";
		document.body.appendChild(area);
		area.select();
		var ok = false;
		try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
		document.body.removeChild(area);
		return ok;
	}

	function flash(button, label) {
		var span = button.querySelector("span");
		var original = span ? span.textContent : "";
		if (span) span.textContent = label;
		button.classList.add("copied");
		setTimeout(function () {
			if (span) span.textContent = original;
			button.classList.remove("copied");
		}, 1800);
	}

	document.querySelectorAll(".copy-yaml").forEach(function (button) {
		button.addEventListener("click", function () {
			var code = document.getElementById(button.dataset.target);
			if (!code) return;
			var text = code.dataset.raw || code.textContent;
			if (navigator.clipboard && window.isSecureContext) {
				navigator.clipboard.writeText(text).then(function () {
					flash(button, "Copied!");
				}, function () {
					flash(button, legacyCopy(text) ? "Copied!" : "Copy failed");
				});
			} else {
				flash(button, legacyCopy(text) ? "Copied!" : "Copy failed");
			}
		});
	});

	// Scroll spy
	var links = Array.prototype.slice.call(document.querySelectorAll(".docs-toc nav a"));
	var sections = links.map(function (a) { return document.querySelector(a.getAttribute("href")); }).filter(Boolean);
	function spy() {
		var current = sections[0];
		sections.forEach(function (s) {
			if (s.getBoundingClientRect().top <= 120) current = s;
		});
		links.forEach(function (a) {
			a.classList.toggle("active", current && a.getAttribute("href") === "#" + current.id);
		});
	}
	window.addEventListener("scroll", spy, { passive: true });
	spy();

	// Open the requested tab via hash, e.g. /docs#advanced
	var hash = (location.hash || "").replace("#", "");
	if (["basic", "advanced", "technical"].indexOf(hash) !== -1) {
		var tab = document.getElementById("tab-" + hash);
		if (tab && window.bootstrap) {
			bootstrap.Tab.getOrCreateInstance(tab).show();
			document.getElementById("examples").scrollIntoView();
		}
	}
	document.querySelectorAll(".config-tab").forEach(function (tab) {
		tab.addEventListener("shown.bs.tab", function () {
			history.replaceState(null, "", "#" + tab.id.replace("tab-", ""));
		});
	});
})();
