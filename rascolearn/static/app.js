"use strict";

const $ = id => document.getElementById(id);
const skillNames = { mixed: "Mixed factoring", monic: "Monic quadratics", nonmonic: "Nonmonic quadratics" };
const dates = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });
let students = [];
let activeId = null;
let dialogWorksheet = null;
let busy = false;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

async function request(path, payload) {
  const options = payload === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  };
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "The request failed.");
  return result;
}

const studentPath = () => "/api/students/" + activeId;

function setStatus(text, error = false, id = "status") {
  $(id).textContent = text;
  $(id).dataset.error = String(error);
}

async function run(operation, statusId = "status") {
  if (busy) return;
  busy = true;
  document.querySelectorAll("button, select, textarea, input").forEach(control => { control.disabled = true; });
  setStatus("Working…", false, statusId);
  try {
    await operation();
    setStatus("", false, statusId);
    if (statusId !== "status") setStatus("");
  } catch (error) {
    setStatus(error.message, true, statusId);
  } finally {
    busy = false;
    document.querySelectorAll("button, select, textarea, input").forEach(control => { control.disabled = false; });
  }
}

function renderRoster() {
  const buttons = students.map(student => {
    const button = element("button", undefined, "student");
    button.type = "button";
    if (student.id === activeId) button.setAttribute("aria-current", "true");
    const initial = element("span", student.name[0], "student-initial");
    initial.setAttribute("aria-hidden", "true");
    button.append(initial, document.createTextNode(student.name));
    button.addEventListener("click", () => selectStudent(student.id));
    return button;
  });
  $("students").replaceChildren(...buttons);
}

function renderChat(messages) {
  const entries = messages.map(message => {
    const entry = element("article", undefined, "message " + message.role);
    entry.append(
      element("strong", message.role === "user" ? "You" : "RascoLearn", "message-label"),
      element("p", message.body),
    );
    return entry;
  });
  const panel = $("messages");
  if (!entries.length) entries.push(element("p", "Start with a lesson plan or build a factoring worksheet for this student.", "empty"));
  panel.replaceChildren(...entries);
  panel.scrollTop = panel.scrollHeight;
}

function score(results) {
  const attempted = results.filter(result => result.correct !== null);
  return attempted.filter(result => result.correct).length + " / " + attempted.length + " answered correctly";
}

function openAnswers(sheet) {
  dialogWorksheet = sheet.id;
  $("answers-title").textContent = "Record answers · Worksheet " + sheet.id;
  const fields = sheet.formats.map((format, index) => {
    const label = element("label");
    const input = element("input");
    input.name = "answer";
    input.setAttribute("aria-label", "Answer " + (index + 1));
    input.placeholder = format === "mc4" ? "A–D" : "Number";
    input.maxLength = format === "mc4" ? 1 : 30;
    input.autocomplete = "off";
    label.append(element("span", String(index + 1)), input);
    return label;
  });
  $("answer-fields").replaceChildren(...fields);
  setStatus("", false, "answers-status");
  $("answers-dialog").showModal();
}

function renderWorksheets(worksheets) {
  const previous = new Set(Array.from($("worksheets").querySelectorAll("details[open]"), node => node.dataset.id));
  const entries = worksheets.map((sheet, index) => {
    const card = element("details", undefined, "sheet");
    card.dataset.id = String(sheet.id);
    card.open = index === 0 || previous.has(card.dataset.id);
    const summary = element("summary", "Worksheet " + sheet.id + " · " + skillNames[sheet.focus]);
    const actions = element("div", undefined, "sheet-actions");
    const base = studentPath() + "/worksheets/" + sheet.id;
    for (const [kind, label] of [["student", "Student PDF"], ["key", "Teacher key"]]) {
      const link = element("a", label, "button secondary");
      link.href = base + "/" + kind + ".pdf";
      link.target = "_blank";
      link.rel = "noopener";
      actions.append(link);
    }
    if (sheet.results === null) {
      const entry = element("button", "Record answers");
      entry.type = "button";
      entry.addEventListener("click", () => openAnswers(sheet));
      actions.append(entry);
      card.append(summary, actions);
    } else {
      const attempt = element("ol", undefined, "recorded");
      for (const result of sheet.results) {
        const outcome = result.correct === null ? "Unanswered" : result.correct ? "Correct" : "Incorrect";
        attempt.append(element("li", (result.answer ? result.answer + " · " : "") + outcome));
      }
      card.append(summary, actions, element("p", score(sheet.results), "muted"), attempt);
    }
    return card;
  });
  if (!entries.length) entries.push(element("p", "Worksheets for this student will appear here.", "empty"));
  $("worksheets").replaceChildren(...entries);
}

function showSnapshot(recent) {
  if (!recent) {
    $("snapshot").replaceChildren(element("p", "No answers recorded yet.", "empty"));
    return;
  }
  const stats = Object.entries(recent.skills).map(([skill, result]) => {
    const line = element("div", undefined, "score-line");
    const value = result.attempted ? result.correct + " / " + result.attempted : "Unanswered";
    line.append(element("span", skillNames[skill]), element("strong", value));
    return line;
  });
  $("snapshot").replaceChildren(element("p", "Worksheet " + recent.worksheet_id, "muted"), ...stats);
}

function renderTimeline(list, rows, label) {
  const entries = rows.map(row => {
    const item = element("li");
    const timestamp = row.created_at.replace(" ", "T") + "Z";
    const time = element("time", dates.format(new Date(timestamp)));
    time.dateTime = timestamp;
    item.append(element("p", label(row)), time);
    return item;
  });
  $(list).replaceChildren(...entries);
}

function renderState(state) {
  $("learner").textContent = state.student.name;
  $("goal").textContent = state.student.goal;
  $("mode").textContent = state.live_model ? "Model connected" : "Local demo";
  $("focus").value = state.focus;
  renderRoster();
  renderChat(state.messages);
  renderWorksheets(state.worksheets);
  showSnapshot(state.recent);
  renderTimeline("notes", state.notes, row => row.body);
  renderTimeline("milestones", state.milestones, row => row.label + " · " + row.value);
}

function selectStudent(id) {
  return run(async () => {
    const state = await request("/api/students/" + id);
    activeId = id;
    location.hash = "student-" + id;
    $("chat").reset();
    $("note-form").reset();
    $("milestone-form").reset();
    $("worksheets").replaceChildren();
    renderState(state);
  });
}

function chat(action, message, focus) {
  if (activeId === null) return;
  return run(async () => {
    const previousWorksheetId = $("worksheets").firstElementChild?.dataset.id;
    const body = { action, message };
    if (focus) body.focus = focus;
    const state = await request(studentPath() + "/chat", body);
    if (action === "message") $("chat").reset();
    renderState(state);
    if (state.worksheets.length && String(state.worksheets[0].id) !== previousWorksheetId) {
      $("practice").scrollIntoView({ block: "nearest" });
    }
  });
}

$("chat").addEventListener("submit", event => {
  event.preventDefault();
  chat("message", $("prompt").value);
});
$("plan").addEventListener("click", () => chat("plan", "Plan the next SAT Math lesson."));
$("make").addEventListener("click", () => {
  const focus = $("focus").value;
  chat("worksheet", "Build a ten-question worksheet on " + skillNames[focus].toLowerCase() + ".", focus);
});
$("close-answers").addEventListener("click", () => $("answers-dialog").close());
$("answers-form").addEventListener("submit", event => {
  event.preventDefault();
  const values = new FormData(event.currentTarget).getAll("answer");
  run(async () => {
    const state = await request(studentPath() + "/worksheets/" + dialogWorksheet + "/answers", { answers: values });
    $("answers-dialog").close();
    renderState(state);
  }, "answers-status");
});
$("draft-note").addEventListener("click", () => {
  if (activeId === null) return;
  run(async () => {
    const result = await request(studentPath() + "/notes/draft", { observations: $("note").value });
    $("note").value = result.draft;
  });
});
for (const [id, route] of [["note-form", "notes"], ["milestone-form", "milestones"]]) {
  $(id).addEventListener("submit", event => {
    event.preventDefault();
    if (activeId === null) return;
    const form = event.currentTarget;
    const payload = Object.fromEntries(new FormData(form));
    run(async () => {
      const state = await request(studentPath() + "/" + route, payload);
      form.reset();
      renderState(state);
    });
  });
}

async function init() {
  try {
    ({ students } = await request("/api/students"));
    const selected = students.find(student => location.hash === "#student-" + student.id);
    if (students.length) await selectStudent((selected || students[0]).id);
  } catch (error) {
    setStatus(error.message, true);
  }
}

init();
