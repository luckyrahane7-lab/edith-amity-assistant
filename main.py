"""EDITH Phase 1: read and summarize attendance from Amizone."""

import os
import re
import shutil
import sys
import subprocess
import time
import urllib.error
import urllib.request
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright
from edith_log import log_exception


ATTENDANCE_LINK_WORDS = ("attendance", "attendence")  # Some portals use this typo.
AMIZONE_UNREACHABLE = "I can’t reach Amizone. Please log in in the Chrome window I opened."
LAST_ATTENDANCE_SNAPSHOT: dict | None = None


def get_attendance_snapshot() -> dict | None:
    """Return the latest structured attendance data for the local dashboard."""
    return deepcopy(LAST_ATTENDANCE_SNAPSHOT)


@dataclass
class SubjectAttendance:
    """One subject's attendance as displayed by the portal."""

    code: str
    name: str
    attended: int
    total: int
    percentage: float


ATTENDANCE_GROUPS = ("danger", "in_between", "good", "excellent")


def _subject_group(percentage: float) -> str:
    """Assign each subject to one exclusive dashboard/report group."""
    if percentage < 80:
        return "danger"
    if percentage < 85:
        return "in_between"
    if percentage < 90:
        return "good"
    return "excellent"


def _make_attendance_snapshot(subjects: list[SubjectAttendance]) -> dict:
    """Build a complete, grouped view and exact grand totals."""
    grouped = {group: [] for group in ATTENDANCE_GROUPS}
    subject_rows = []
    for subject in subjects:
        absent = max(0, subject.total - subject.attended)
        group_key = _subject_group(subject.percentage)
        classes_needed = _classes_to_reach_75(subject.attended, subject.total)
        row = {
            "code": subject.code,
            "name": subject.name,
            "attended": subject.attended,
            "absent": absent,
            "total": subject.total,
            "percentage": subject.percentage,
            "percentage_rounded": round(subject.percentage, 1),
            "group": {
                "danger": "Danger",
                "in_between": "In between",
                "good": "Good",
                "excellent": "Excellent",
            }[group_key],
            "classes_needed_to_reach_75": classes_needed,
            "classes_i_can_still_miss_and_stay_at_75": max(
                0, (4 * subject.attended - 3 * subject.total) // 3
            ),
        }
        subject_rows.append(row)
        grouped[group_key].append(row)

    for rows in grouped.values():
        rows.sort(key=lambda row: row["percentage"])
    total_attended = sum(row["attended"] for row in subject_rows)
    total_absent = sum(row["absent"] for row in subject_rows)
    total_classes = sum(row["total"] for row in subject_rows)
    totals = {
        "subjects": len(subject_rows),
        "attended": total_attended,
        "absent": total_absent,
        "total": total_classes,
        "overall": total_attended * 100 / total_classes if total_classes else 0.0,
    }
    totals["overall_rounded"] = round(totals["overall"], 1)
    return {
        "overall": totals["overall"],
        "totals": totals,
        "subjects": subject_rows,
        "groups": grouped,
        "group_counts": {name: len(rows) for name, rows in grouped.items()},
        "weakest_subject": min(subject_rows, key=lambda row: row["percentage"], default=None),
    }


def _read_my_attendance(page) -> tuple[list[SubjectAttendance], str, int | None]:
    """Scroll the panel and parse repeating subject, percentage, and count lines."""
    result = {"panelText": "", "panelFound": False, "atEnd": True}
    collected_subjects: dict[str, SubjectAttendance] = {}
    no_new_at_end = 0

    for step_index in range(100):
        result = page.evaluate(
            """(firstStep) => {
                const clean = value => (value || '').replace(/\\s+/g, ' ').trim();
                const visible = element => element.getClientRects().length > 0;
                const headings = Array.from(document.querySelectorAll('body *'))
                    .filter(element => visible(element) && clean(element.innerText).toLowerCase() === 'my attendance');
                const heading = headings.sort((a, b) => clean(a.innerText).length - clean(b.innerText).length)[0];
                if (!heading) return { panelFound: false, panelText: '', cards: [], atEnd: true };

                // Find the My Attendance panel from its heading and panel labels.
                let panel = heading.parentElement;
                let nearby = panel;
                for (let level = 0; panel && panel !== document.body && level < 8; level++, panel = panel.parentElement) {
                    const panelLabel = `${panel.id} ${typeof panel.className === 'string' ? panel.className : ''}`;
                    if (/my[-_ ]?attendance|attendance[-_ ]?panel/i.test(panelLabel)) {
                        nearby = panel;
                        break;
                    }
                    if (level < 4) nearby = panel;
                }
                panel = nearby || heading.parentElement;
                if (firstStep) heading.scrollIntoView({ block: 'center' });

                // Step all scrollable ancestors, then the page, instead of jumping
                // straight to the bottom so incremental loading can fire repeatedly.
                const scrollers = [];
                for (const element of panel.querySelectorAll('*')) {
                    if (element.scrollHeight > element.clientHeight + 4) scrollers.push(element);
                }
                let ancestor = panel;
                while (ancestor && ancestor !== document.body) {
                    if (ancestor.scrollHeight > ancestor.clientHeight + 4 && !scrollers.includes(ancestor)) {
                        scrollers.push(ancestor);
                    }
                    ancestor = ancestor.parentElement;
                }
                const pageScroller = document.scrollingElement;
                if (pageScroller && pageScroller.scrollHeight > pageScroller.clientHeight + 4 && !scrollers.includes(pageScroller)) {
                    scrollers.push(pageScroller);
                }
                const atEnd = scrollers.every(element => element.scrollTop + element.clientHeight >= element.scrollHeight - 5);
                for (const element of scrollers) {
                    const step = Math.max(180, Math.floor(element.clientHeight * 0.75));
                    element.scrollTop = Math.min(element.scrollTop + step, element.scrollHeight);
                }
                return { panelFound: true, panelText: panel.innerText || '', atEnd };
            }""",
            step_index == 0,
        )
        if not result.get("panelFound"):
            break

        new_card_found = False
        visible_subjects = _parse_attendance_blocks(result.get("panelText", ""))
        for subject in visible_subjects:
            code_key = subject.code.upper()
            if code_key not in collected_subjects:
                new_card_found = True
            collected_subjects[code_key] = subject

        if result.get("atEnd") and not new_card_found:
            no_new_at_end += 1
            if no_new_at_end >= 3:
                break
        else:
            no_new_at_end = 0
        page.wait_for_timeout(350)

    subjects = list(collected_subjects.values())
    panel_text = result.get("panelText", "")
    chart_total = _attendance_chart_total(panel_text)
    return subjects, panel_text, chart_total


def _parse_attendance_blocks(panel_text: str) -> list[SubjectAttendance]:
    """Read blocks of: code and subject, percentage, attended/total."""
    lines = [line.strip() for line in panel_text.splitlines() if line.strip()]
    subjects: list[SubjectAttendance] = []
    index = 0
    while index + 2 < len(lines):
        subject_line, percent_line, count_line = lines[index:index + 3]
        percent_match = re.fullmatch(r"(\d{1,3}(?:\.\d+)?)\s*%", percent_line)
        count_match = re.fullmatch(r"(\d+)\s*/\s*(\d+)", count_line)
        if " " not in subject_line or not (percent_match and count_match):
            index += 1
            continue

        # Codes are intentionally not pattern-checked; some end in a letter.
        code, name = subject_line.split(maxsplit=1)
        attended, total = int(count_match.group(1)), int(count_match.group(2))
        percentage = float(percent_match.group(1))
        if total > 0 and 0 <= percentage <= 100:
            subjects.append(SubjectAttendance(code, name, attended, total, percentage))
            index += 3
        else:
            index += 1
    return subjects


def _attendance_chart_total(panel_text: str) -> int | None:
    """Extract the three donut legend counts when they appear in panel text."""
    labels = (
        re.compile(r"above\s*85\s*%", re.I),
        re.compile(r"75\s*%\s*(?:to|[-–])\s*85\s*%", re.I),
        re.compile(r"below\s*75\s*%", re.I),
    )
    counts = []
    for label in labels:
        match = label.search(panel_text)
        if not match:
            return None
        before = panel_text[max(0, match.start() - 35):match.start()]
        after = panel_text[match.end():match.end() + 35]
        before_numbers = [int(value) for value in re.findall(r"\b\d+\b", before) if value not in {75, 85}]
        after_numbers = [int(value) for value in re.findall(r"\b\d+\b", after) if value not in {75, 85}]
        if after_numbers:
            counts.append(after_numbers[0])
        elif before_numbers:
            counts.append(before_numbers[-1])
        else:
            return None
    return sum(counts)


def _classes_to_reach_75(attended: int, total: int) -> int:
    """Find the fewest consecutive attended classes needed to reach 75%."""
    if total <= 0 or attended / total >= 0.75:
        return 0
    return max(0, 3 * total - 4 * attended)


def _open_attendance_page(page) -> bool:
    """Follow an attendance link if the open page is not already the dashboard."""
    configured_url = os.getenv("AMIZONE_ATTENDANCE_URL", "").strip()
    if configured_url:
        page.goto(configured_url, wait_until="domcontentloaded")
        return True

    for phrase in ATTENDANCE_LINK_WORDS:
        link = page.get_by_role("link", name=re.compile(phrase, re.I)).first
        try:
            if link.is_visible(timeout=1200):
                link.click()
                page.wait_for_load_state("domcontentloaded", timeout=10000)
                return True
        except PlaywrightTimeoutError:
            pass
    return False


def _find_chrome() -> str | None:
    """Locate the installed Chrome executable without depending on PATH."""
    found = shutil.which("chrome")
    if found:
        return found
    relative_path = os.path.join("Google", "Chrome", "Application", "chrome.exe")
    for base in (os.getenv("PROGRAMFILES"), os.getenv("PROGRAMFILES(X86)"), os.getenv("LOCALAPPDATA")):
        if base:
            candidate = os.path.join(base, relative_path)
            if os.path.isfile(candidate):
                return candidate
    return None


def _start_amizone_chrome() -> bool:
    """Open a visible Chrome window with EDITH's remote-debugging profile."""
    chrome = _find_chrome()
    if not chrome:
        return False
    project_dir = Path(__file__).resolve().parent
    profile = project_dir / ".chrome_profile"
    arguments = [
        chrome,
        "--remote-debugging-port=9222",
        f"--user-data-dir={profile}",
        "https://amizone.net/",
    ]
    try:
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) if os.name == "nt" else 0
        subprocess.Popen(arguments, cwd=str(project_dir), creationflags=flags)
        return True
    except OSError:
        return False


def _wait_for_cdp(timeout_seconds: float = 10.0) -> bool:
    """Wait briefly for Chrome's local DevTools endpoint to become available."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen("http://localhost:9222/json/version", timeout=0.6):
                return True
        except (urllib.error.URLError, TimeoutError, OSError):
            time.sleep(0.3)
    return False


def get_attendance() -> str:
    """Run attendance retrieval with an outer guard for startup failures too."""
    try:
        return _get_attendance_impl()
    except Exception as error:
        log_exception("attendance retrieval", error)
        return "I couldn't read attendance. Check the Amizone tab and try again."


def _get_attendance_impl() -> str:
    """Attach to open Chrome, read attendance, print a table, and return a summary."""
    global LAST_ATTENDANCE_SNAPSHOT
    LAST_ATTENDANCE_SNAPSHOT = None
    with sync_playwright() as playwright:
        page = None
        try:
            # Attach to the user's already-open Chrome; never launch or close Chrome.
            try:
                browser = playwright.chromium.connect_over_cdp("http://localhost:9222")
            except Exception:
                if not _start_amizone_chrome() or not _wait_for_cdp(10.0):
                    return AMIZONE_UNREACHABLE
                try:
                    # Retry the CDP attachment once after the visible browser starts.
                    browser = playwright.chromium.connect_over_cdp("http://localhost:9222")
                except Exception:
                    return AMIZONE_UNREACHABLE
            pages = [page for context in browser.contexts for page in context.pages]
            page = next((tab for tab in pages if "amizone" in tab.url.lower()), None)
            if page is None:
                raise RuntimeError("No open Amizone tab was found in Chrome.")

            # Read only the dashboard's My Attendance cards, not the chart legend.
            subjects, panel_text, chart_total = _read_my_attendance(page)
            if not subjects and _open_attendance_page(page):
                page.wait_for_timeout(1200)
                subjects, panel_text, chart_total = _read_my_attendance(page)
            if not subjects:
                print("Found 0 subjects")
                if chart_total is not None:
                    print(f"Donut chart total: {chart_total} subjects")
                    print(f"Warning: found 0 subject cards, but the attendance chart counts add up to {chart_total}.")
                print("Visible text of the My Attendance panel:")
                print(panel_text or "(panel not found or no visible text)")
                return "I couldn't find the subject cards in the My Attendance panel."

            LAST_ATTENDANCE_SNAPSHOT = _make_attendance_snapshot(subjects)
            overall = LAST_ATTENDANCE_SNAPSHOT["overall"]
            _print_table(LAST_ATTENDANCE_SNAPSHOT)
            print(f"Found {len(subjects)} subjects")
            if chart_total is None:
                print("Warning: could not read the donut chart counts to verify all subjects.")
                print("Full visible text of the My Attendance panel:")
                print(panel_text or "(no visible text)")
            else:
                print(f"Donut chart total: {chart_total} subjects")
                if len(subjects) != chart_total:
                    print(
                        f"Warning: found {len(subjects)} subject cards, but the attendance chart "
                        f"counts add up to {chart_total}."
                    )
                    print("Full visible text of the My Attendance panel:")
                    print(panel_text or "(no visible text)")

            totals = LAST_ATTENDANCE_SNAPSHOT["totals"]
            return (
                f"Attendance refreshed for {totals['subjects']} subjects. "
                f"Overall attendance is {totals['overall']:.1f} percent."
            )
        except Exception as error:
            # Report diagnostics and return a sentence instead of propagating errors.
            log_exception("attendance reading", error)
            try:
                print(f"EDITH error: {error}", file=sys.stderr)
                if page is not None:
                    print(f"Page URL: {page.url}", file=sys.stderr)
                    print(f"Page title: {page.title()}", file=sys.stderr)
            except Exception:
                pass
            return "I couldn't read attendance. Check the Amizone tab and try again."


def _print_table(snapshot: dict) -> None:
    """Print grand totals and a complete subject table grouped by percentage."""
    totals = snapshot["totals"]
    print("GRAND TOTALS")
    print(
        f"Subjects: {totals['subjects']} | Attended: {totals['attended']} | "
        f"Absent: {totals['absent']} | Total classes: {totals['total']} | "
        f"Overall: {totals['overall']:.1f}%"
    )
    headers = (
        "Code", "Subject", "Attended", "Absent", "Total", "Attendance",
        "Need to 75%", "Can still miss at 75%",
    )
    widths = list(map(len, headers))
    rows_by_group: list[tuple[str, list[tuple[str, ...]]]] = []
    labels = {
        "danger": "Danger (<80%)",
        "in_between": "In between (80–84.9%)",
        "good": "Good (85–89.9%)",
        "excellent": "Excellent (90% and above)",
    }
    for group in ATTENDANCE_GROUPS:
        rows = []
        for subject in snapshot["groups"][group]:
            rows.append((
                subject["code"], subject["name"], str(subject["attended"]),
                str(subject["absent"]), str(subject["total"]),
                f"{subject['percentage']:.2f}%",
                str(subject["classes_needed_to_reach_75"]),
                str(subject["classes_i_can_still_miss_and_stay_at_75"]),
            ))
        rows_by_group.append((group, rows))
        for row in rows:
            widths = [max(widths[i], len(row[i])) for i in range(len(headers))]

    divider = "+-" + "-+-".join("-" * width for width in widths) + "-+"
    for group, rows in rows_by_group:
        print(f"\n{labels[group]} — {len(rows)} subject(s)")
        print(divider)
        print("| " + " | ".join(headers[i].ljust(widths[i]) for i in range(len(headers))) + " |")
        print(divider)
        for row in rows:
            print("| " + " | ".join(row[i].ljust(widths[i]) for i in range(len(headers))) + " |")
        print(divider)


if __name__ == "__main__":
    try:
        print(get_attendance())
    except Exception as error:
        print(f"EDITH: {error}", file=sys.stderr)
        sys.exit(1)
