(() => {
  "use strict";

  const stateColors = {
    sleeping: "#4a9fff",
    booting: "#ffbd62",
    listening: "#42eaff",
    transcribing: "#ffbd62",
    thinking: "#9a83ff",
    speaking: "#59ffc1",
    offline: "#ff5e78",
  };
  const stateCopy = {
    sleeping: ["SLEEPING", "Say “Wake up E.D.I.T.H” to begin."],
    booting: ["BOOTING", "Neural interface initializing."],
    listening: ["LISTENING", "I’m listening."],
    transcribing: ["TRANSCRIBING", "Converting speech to text."],
    thinking: ["THINKING", "Processing your request."],
    speaking: ["SPEAKING", "EDITH is responding."],
    offline: ["OFFLINE", "Can’t reach EDITH. Waiting to reconnect."],
  };

  const orb = document.getElementById("orb");
  const statusLine = document.getElementById("status-line");
  const statusCaption = document.getElementById("status-caption");
  const attendanceRing = document.getElementById("attendance-ring");
  const overallValue = document.getElementById("overall-value");
  const subjectGrid = document.getElementById("subject-grid");
  const transcriptList = document.getElementById("transcript-list");
  const bootOverlay = document.getElementById("boot-overlay");

  let lastTranscriptId = 0;
  let attendanceSignature = "";
  let transcriptLength = 0;

  function updateClock() {
    const now = new Date();
    document.getElementById("clock").textContent = new Intl.DateTimeFormat(undefined, {
      hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
    }).format(now);
    document.getElementById("date").textContent = new Intl.DateTimeFormat(undefined, {
      weekday: "short", day: "2-digit", month: "short", year: "numeric",
    }).format(now).toUpperCase();
  }

  function updateStatus(status) {
    const normalized = stateCopy[status] ? status : "sleeping";
    const [label, caption] = stateCopy[normalized];
    orb.dataset.state = normalized;
    statusLine.textContent = label;
    statusCaption.textContent = caption;
    document.documentElement.style.setProperty("--state", stateColors[normalized]);
    const connection = document.getElementById("connection-state");
    connection.classList.toggle("offline", normalized === "offline");
    connection.lastChild.textContent = normalized === "offline" ? " OFFLINE" : " SYSTEM ONLINE";
  }

  function renderAttendance(attendance) {
    const signature = JSON.stringify(attendance);
    if (signature === attendanceSignature) return;
    attendanceSignature = signature;

    if (!attendance || !Array.isArray(attendance.subjects)) {
      overallValue.textContent = "—";
      attendanceRing.style.setProperty("--progress", "0deg");
      document.getElementById("attendance-state").textContent = "AWAITING DATA";
      document.getElementById("attendance-note").textContent = "Ask EDITH for your attendance.";
      document.getElementById("subject-count").textContent = "—";
      document.getElementById("attended-total").textContent = "—";
      document.getElementById("absent-total").textContent = "—";
      document.getElementById("classes-total").textContent = "—";
      subjectGrid.replaceChildren(makeEmptyState("No attendance data yet", "Ask EDITH for your attendance."));
      return;
    }

    const subjects = attendance.subjects;
    const totals = attendance.totals || {};
    const groups = attendance.groups || groupSubjects(subjects);
    const groupCounts = attendance.group_counts || Object.fromEntries(
      Object.entries(groups).map(([name, rows]) => [name, rows.length]),
    );
    const overall = Number(totals.overall ?? attendance.overall) || 0;
    const dangerCount = groupCounts.danger || 0;
    overallValue.textContent = `${overall.toFixed(1)}%`;
    attendanceRing.style.setProperty("--progress", `${Math.max(0, Math.min(100, overall)) * 3.6}deg`);
    document.getElementById("attendance-state").textContent = dangerCount ? "ACTION ADVISED" : "ON TRACK";
    document.getElementById("attendance-note").textContent = dangerCount
      ? `${dangerCount} subject${dangerCount === 1 ? "" : "s"} in Danger, below 80%.`
      : "No subjects are below 80%.";
    document.getElementById("subject-count").textContent = String(totals.subjects ?? subjects.length);
    document.getElementById("attended-total").textContent = String(totals.attended ?? subjects.reduce((sum, subject) => sum + Number(subject.attended || 0), 0));
    document.getElementById("absent-total").textContent = String(totals.absent ?? subjects.reduce(
      (sum, subject) => sum + Number(subject.absent ?? Math.max(0, Number(subject.total || 0) - Number(subject.attended || 0))), 0,
    ));
    document.getElementById("classes-total").textContent = String(totals.total ?? subjects.reduce((sum, subject) => sum + Number(subject.total || 0), 0));

    const fragment = document.createDocumentFragment();
    const groupOrder = ["danger", "good", "excellent", "in_between"];
    const groupLabels = {
      danger: "Danger · below 80%",
      good: "Good · 85% to 89.9%",
      excellent: "Excellent · 90% and above",
      in_between: "In between · 80% to 84.9%",
    };
    for (const groupName of groupOrder) {
      const groupSubjects = groups[groupName] || [];
      const section = document.createElement("section");
      section.className = `subject-group ${groupName}`;
      const heading = document.createElement("div");
      heading.className = "subject-group-heading";
      const label = document.createElement("span");
      label.textContent = groupLabels[groupName];
      const count = document.createElement("span");
      count.className = "group-count";
      count.textContent = `${groupCounts[groupName] || groupSubjects.length}`;
      heading.append(label, count);
      const cards = document.createElement("div");
      cards.className = "subject-group-cards";
      for (const subject of groupSubjects) cards.appendChild(makeSubjectCard(subject, groupName));
      if (!groupSubjects.length) cards.appendChild(makeEmptyState("No subjects", ""));
      section.append(heading, cards);
      fragment.appendChild(section);
    }
    if (subjects.length === 0) fragment.replaceChildren(makeEmptyState("No subject cards found", "Check the Amizone attendance panel."));
    subjectGrid.replaceChildren(fragment);
  }

  function groupSubjects(subjects) {
    const groups = { danger: [], in_between: [], good: [], excellent: [] };
    for (const subject of subjects) {
      const percent = Number(subject.percentage) || 0;
      const group = percent < 80 ? "danger" : percent < 85 ? "in_between" : percent < 90 ? "good" : "excellent";
      groups[group].push(subject);
    }
    return groups;
  }

  function makeSubjectCard(subject, groupName) {
    const percentage = Math.max(0, Math.min(100, Number(subject.percentage) || 0));
    const card = document.createElement("article");
    card.className = `subject-card ${groupName}`;

    const top = document.createElement("div");
    top.className = "subject-topline";
    const code = document.createElement("span");
    code.className = "subject-code";
    code.textContent = subject.code || "—";
    const pct = document.createElement("span");
    pct.className = "subject-percent";
    pct.textContent = `${percentage.toFixed(2)}%`;
    top.append(code, pct);

    const name = document.createElement("div");
    name.className = "subject-name";
    name.textContent = subject.name || "Subject name unavailable";
    name.title = name.textContent;
    const count = document.createElement("div");
    count.className = "subject-count";
    const absent = subject.absent ?? Math.max(0, Number(subject.total || 0) - Number(subject.attended || 0));
    count.textContent = `${subject.attended ?? 0} attended · ${absent} absent · ${subject.total ?? 0} total classes`;
    const meter = document.createElement("div");
    meter.className = "subject-meter";
    const fill = document.createElement("span");
    fill.style.width = `${percentage}%`;
    meter.appendChild(fill);
    card.append(top, name, count, meter);
    if (groupName === "danger") {
      const recovery = document.createElement("div");
      recovery.className = "subject-recovery";
      recovery.textContent = `${subject.classes_needed_to_reach_75 ?? 0} consecutive classes to reach 75% · can miss ${subject.classes_i_can_still_miss_and_stay_at_75 ?? 0} and stay at 75%`;
      card.appendChild(recovery);
    }
    return card;
  }

  function makeEmptyState(title, subtitle) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    const label = document.createElement("span");
    label.textContent = title;
    const detail = document.createElement("span");
    detail.textContent = subtitle;
    empty.append(label, detail);
    return empty;
  }

  function appendTranscript(items) {
    const fresh = items.filter((item) => item.id > lastTranscriptId);
    if (fresh.length === 0) return;
    if (transcriptLength === 0) transcriptList.replaceChildren();

    const fragment = document.createDocumentFragment();
    for (const item of fresh) {
      const entry = document.createElement("div");
      entry.className = `transcript-entry ${item.speaker === "EDITH" ? "edith" : "user"}`;
      const speaker = document.createElement("span");
      speaker.className = "transcript-speaker";
      speaker.textContent = item.speaker === "EDITH" ? "EDITH" : "YOU";
      const message = document.createElement("span");
      message.className = "transcript-message";
      message.textContent = item.text;
      const time = document.createElement("span");
      time.className = "transcript-time";
      time.textContent = item.time || "";
      entry.append(speaker, message, time);
      fragment.appendChild(entry);
      lastTranscriptId = Math.max(lastTranscriptId, item.id);
    }
    transcriptList.appendChild(fragment);
    while (transcriptList.children.length > 60) transcriptList.firstElementChild.remove();
    transcriptLength = transcriptList.children.length;
    transcriptList.scrollTop = transcriptList.scrollHeight;
    document.getElementById("transcript-count").textContent = `${transcriptLength} / 60`;
  }

  async function refreshState() {
    try {
      const response = await fetch("/api/state", { cache: "no-store" });
      if (!response.ok) throw new Error("state unavailable");
      const state = await response.json();
      updateStatus(state.status);
      renderAttendance(state.attendance);
      appendTranscript(state.transcript || []);
    } catch (_error) {
      updateStatus("offline");
    }
    window.setTimeout(refreshState, 650);
  }

  updateClock();
  window.setInterval(updateClock, 1000);
  window.setTimeout(() => bootOverlay.classList.add("finished"), 2400);
  refreshState();
})();
