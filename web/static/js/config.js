/* Pulse guild config editor.
 * Keeps the existing save contract: PUT /api/<gid>/config with JSON {newConfig}.
 * Adds line numbers (Ace gutter), Tab = 2 spaces, dirty/saved state, live
 * indentation checks, Copy YAML, Download Backup, Reset and Ctrl/Cmd+S.
 */
(function (global) {
	"use strict";

	var ALERT_IDS = ["success", "error", "malformed-config", "not-editor", "yaml-warning", "helper-status"];
	var editor = null;
	var savedText = "";
	var guildId = null;
	var saving = false;

	function $(id) { return document.getElementById(id); }

	function hideAlerts(except) {
		ALERT_IDS.forEach(function (id) {
			if (id === except) return;
			var el = $(id);
			if (el) el.classList.add("d-none");
		});
	}

	function showAlert(id) {
		hideAlerts(id);
		var el = $(id);
		if (el) el.classList.remove("d-none");
	}

	function helperStatus(message) {
		var text = $("helper-status-text");
		if (text) text.textContent = message;
		showAlert("helper-status");
		setTimeout(function () {
			var el = $("helper-status");
			if (el) el.classList.add("d-none");
		}, 3500);
	}

	function getValue() {
		if (editor) return editor.getValue();
		var el = $("e");
		return el ? el.textContent : "";
	}

	function setState(state, label) {
		var el = $("editor-state");
		if (!el) return;
		el.dataset.state = state;
		var text = $("editor-state-text");
		if (text) text.textContent = label;
	}

	/* Lightweight YAML sanity checks that catch the most common mistakes. */
	function lint(text) {
		var lines = text.split("\n");
		for (var i = 0; i < lines.length; i++) {
			var line = lines[i];
			var indent = line.match(/^[ \t]*/)[0];
			if (indent.indexOf("\t") !== -1) {
				return "Line " + (i + 1) + ": tabs can't be used for YAML indentation. Use 2 spaces instead.";
			}
		}
		return null;
	}

	function refreshState() {
		var text = getValue();
		var linesEl = $("editor-lines");
		if (linesEl) {
			var count = text === "" ? 0 : text.split("\n").length;
			linesEl.textContent = count + (count === 1 ? " line" : " lines");
		}
		var problem = lint(text);
		var warn = $("yaml-warning");
		if (warn) {
			if (problem) {
				var warnText = $("yaml-warning-text");
				if (warnText) warnText.textContent = problem;
				warn.classList.remove("d-none");
			} else {
				warn.classList.add("d-none");
			}
		}
		if (saving) return;
		if (problem) {
			setState("error", "Check syntax");
		} else if (text !== savedText) {
			setState("dirty", "Unsaved changes");
		} else {
			setState("saved", "Saved");
		}
	}

	function updateCursor() {
		if (!editor) return;
		var pos = editor.getCursorPosition();
		var el = $("editor-cursor");
		if (el) el.textContent = "Ln " + (pos.row + 1) + ", Col " + (pos.column + 1);
	}

	function fallbackCopy(text) {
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

	function copyYaml() {
		var text = getValue();
		if (navigator.clipboard && window.isSecureContext) {
			navigator.clipboard.writeText(text).then(
				function () { helperStatus("YAML copied to clipboard."); },
				function () { helperStatus(fallbackCopy(text) ? "YAML copied to clipboard." : "Could not copy. Select the text and copy manually."); }
			);
		} else {
			helperStatus(fallbackCopy(text) ? "YAML copied to clipboard." : "Could not copy. Select the text and copy manually.");
		}
	}

	function downloadYaml() {
		var blob = new Blob([getValue()], { type: "text/yaml;charset=utf-8" });
		var url = URL.createObjectURL(blob);
		var a = document.createElement("a");
		var stamp = new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-");
		a.href = url;
		a.download = "pulse-" + (guildId || "guild") + "-config-" + stamp + ".yml";
		document.body.appendChild(a);
		a.click();
		document.body.removeChild(a);
		setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
		helperStatus("Backup downloaded.");
	}

	function resetYaml() {
		if (getValue() === savedText) {
			helperStatus("Nothing to reset. The editor matches the last saved config.");
			return;
		}
		if (!window.confirm("Discard unsaved changes and restore the last saved config?")) return;
		if (editor) {
			editor.setValue(savedText, -1);
			editor.focus();
		}
		hideAlerts();
		refreshState();
		helperStatus("Restored the last saved config.");
	}

	function updateConfig(gid) {
		gid = gid || guildId;
		var text = getValue();
		hideAlerts();
		saving = true;
		setState("saving", "Saving…");
		var saveBtn = $("save-config");
		if (saveBtn) saveBtn.disabled = true;

		function done() {
			saving = false;
			if (saveBtn) saveBtn.disabled = false;
		}

		fetch("/api/" + encodeURIComponent(gid) + "/config", {
			method: "PUT",
			headers: { "Content-Type": "application/json" },
			credentials: "same-origin",
			body: JSON.stringify({ newConfig: text })
		}).then(function (res) {
			done();
			if (res.ok) {
				savedText = text;
				showAlert("success");
				refreshState();
				return;
			}
			if (res.status === 400) {
				showAlert("malformed-config");
			} else if (res.status === 403) {
				showAlert("not-editor");
			} else if (res.status === 401 || (res.redirected && res.url.indexOf("/api/login") !== -1)) {
				showAlert("error");
			} else {
				showAlert("error");
			}
			setState("error", "Not saved");
		}).catch(function (err) {
			done();
			showAlert("error");
			setState("error", "Not saved");
			if (global.console) console.error("Failed to update config", err);
		});
	}

	function init(options) {
		options = options || {};
		guildId = options.guildId || null;
		var el = $("e");
		if (!el) return;

		if (global.ace) {
			editor = global.ace.edit("e");
			try { editor.setTheme("ace/theme/tomorrow_night"); } catch (e) { /* theme optional */ }
			editor.getSession().setMode("ace/mode/yaml");
			editor.setFontSize("14px");
			editor.setShowPrintMargin(false);
			editor.setOption("showLineNumbers", true);
			editor.setOption("showFoldWidgets", false);
			editor.setOption("tabSize", 2);
			editor.setOption("useSoftTabs", true);
			editor.setOption("displayIndentGuides", true);
			editor.setOption("scrollPastEnd", 0.2);
			editor.setOption("wrap", false);
			editor.getSession().setUseSoftTabs(true);
			editor.getSession().setTabSize(2);
			editor.commands.addCommand({
				name: "pulseIndentTwoSpaces",
				bindKey: { win: "Tab", mac: "Tab" },
				exec: function (ed) {
					if (ed.getReadOnly()) return;
					if (ed.selection.isEmpty()) {
						ed.insert("  ");
					} else {
						ed.indent();
					}
				},
				multiSelectAction: "forEach"
			});
			editor.commands.addCommand({
				name: "pulseSave",
				bindKey: { win: "Ctrl-S", mac: "Cmd-S" },
				exec: function () { updateConfig(guildId); }
			});
			editor.getSession().on("change", function () { refreshState(); });
			editor.getSelection().on("changeCursor", updateCursor);
			editor.focus();
		}

		savedText = getValue();
		refreshState();
		updateCursor();

		var copyBtn = $("copy-yaml");
		if (copyBtn) copyBtn.addEventListener("click", copyYaml);
		var dlBtn = $("download-yaml");
		if (dlBtn) dlBtn.addEventListener("click", downloadYaml);
		var resetBtn = $("reset-yaml");
		if (resetBtn) resetBtn.addEventListener("click", resetYaml);

		document.addEventListener("keydown", function (event) {
			if ((event.ctrlKey || event.metaKey) && (event.key === "s" || event.key === "S")) {
				if (!editor) {
					event.preventDefault();
					updateConfig(guildId);
				}
			}
		});

		global.addEventListener("beforeunload", function (event) {
			if (getValue() !== savedText) {
				event.preventDefault();
				event.returnValue = "";
			}
		});
	}

	global.updateConfig = updateConfig;
	global.PulseEditor = { init: init, lint: lint };
})(window);
