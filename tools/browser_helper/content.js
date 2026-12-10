// Injected into the form page only when the user clicks Insert (or the popup opens, to read the
// focused field's maxlength). It fills the field that is focused right now and nothing
// else: it never clicks, never submits, never moves focus to another field.
// Re-injecting is harmless (function declarations only).

function focusedField() {
  let el = document.activeElement;
  while (el && el.shadowRoot && el.shadowRoot.activeElement) el = el.shadowRoot.activeElement;
  return el;
}

function isTextInput(el) {
  if (!(el instanceof HTMLInputElement)) return false;
  const t = (el.getAttribute("type") || "text").toLowerCase();
  return ["text", "search", "email", "url", "tel", ""].includes(t);
}

function fieldKind(el) {
  if (!el || el === document.body || el === document.documentElement) return null;
  if (el instanceof HTMLTextAreaElement) return "textarea";
  if (isTextInput(el)) return "input";
  if (el.isContentEditable) return "editable";
  return null;
}

// What the popup needs to know about the focused field (null when nothing fillable).
function focusedFieldInfo() {
  const el = focusedField();
  const kind = fieldKind(el);
  if (!kind) {
    const tag = el && el.tagName;
    return { kind: null, inFrame: tag === "IFRAME" || tag === "FRAME" };
  }
  const max = kind === "editable" ? 0 : el.maxLength;
  return { kind, maxLength: max > 0 ? max : null };
}

function setNativeValue(el, text) {
  // React (and similar) track the value on the element itself; the prototype's setter
  // updates the DOM value underneath that so the following input event is noticed.
  const proto = el instanceof HTMLTextAreaElement
    ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
  setter.call(el, text);
}

function insertAnswer(text) {
  const el = focusedField();
  const kind = fieldKind(el);
  if (!kind) return { ok: false, reason: "Click the answer box on the form first" };
  if (el.disabled || el.readOnly) return { ok: false, reason: "That box can't be edited" };
  text = String(text == null ? "" : text);
  if (kind === "editable") {
    // Select the box's contents and type over them, so rich editors see real input.
    const sel = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(el);
    sel.removeAllRanges();
    sel.addRange(range);
    let done = false;
    try {
      done = document.execCommand("insertText", false, text);
    } catch (e) {
      done = false;
    }
    if (!done || el.textContent !== text) {
      el.textContent = text;
      el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: text }));
    }
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return { ok: true };
  }
  setNativeValue(el, text);
  el.dispatchEvent(new Event("input", { bubbles: true }));
  el.dispatchEvent(new Event("change", { bubbles: true }));
  return { ok: true };
}
