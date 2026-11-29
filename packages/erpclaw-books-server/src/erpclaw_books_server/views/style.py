"""The CSS for the card page. One string, no outside file."""

STYLE = """body{background:#f5f1ea;color:#111;font-family:system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;padding:2em 1em}
.page{max-width:46em;margin:0 auto}
.who{color:#6b7280;font-size:.85em;text-align:right;margin:0 0 .6em}
.card{background:#fff;border-radius:14px;border:1px solid #d97706;box-shadow:0 0 24px rgba(217,119,6,.18),0 2px 8px rgba(0,0,0,.06);padding:1.4em 1.6em}
.card-head{display:flex;justify-content:space-between;align-items:flex-start;gap:1em}
.head-left{display:flex;gap:.6em;align-items:flex-start}
.triangle{color:#d97706;font-size:1.3em;line-height:1}
.confirm{color:#92400e;font-size:.75em;letter-spacing:.12em;text-transform:uppercase;font-weight:700;margin:0}
.title{font-weight:700;font-size:1.25em;line-height:1.3;margin:.15em 0 0}
.pill{display:inline-block;border-radius:1em;padding:.15em .9em;font-size:.85em;white-space:nowrap}
.pill-waits{background:#fef3c7;color:#92400e;border:1px solid #fcd34d}
.pill-done{background:#dcfce7;color:#166534;border:1px solid #86efac}
.pill-grey{background:#f3f4f6;color:#4b5563;border:1px solid #d1d5db}
.rows{background:#f9fafb;border:1px solid #e5e7eb;border-radius:8px;margin:1em 0;padding:.4em .8em}
.rows table{border-collapse:collapse;width:100%}
.rows td{padding:.3em .6em;vertical-align:top}
.rows td.label{color:#6b7280;width:30%}
.rows td.value{color:#111}
.warnings{list-style:none;margin:.8em 0;padding:0}
.warnings li{margin:.25em 0;color:#111}
.warnings .mark{color:#d97706;font-weight:700;margin-right:.4em}
details{margin:1em 0}
summary{color:#166534;cursor:pointer}
.details-block h3{font-size:1em;margin:1em 0 .4em}
.details-block ul{margin:.2em 0;padding-left:1.2em}
.details-block li{margin:.2em 0}
.question{margin:1em 0 .6em}
.fresh{font-weight:700;margin:1em 0 0}
.answer-line{margin:.6em 0}
.answer-line-yes{color:#3a5a4e;font-weight:600}
.note-text{margin:.4em 0;white-space:pre-wrap}
.buttons{display:flex;justify-content:flex-end;gap:.6em;margin-top:.8em;flex-wrap:wrap}
.btn-no{background:#fff;border:1px solid #d1d5db;border-radius:6px;padding:.45em 1.1em;cursor:pointer;color:#111}
.btn-change{background:#fff;border:1px solid #d1d5db;border-radius:6px;padding:.45em 1.1em;cursor:pointer;color:#111}
.btn-yes{background:#3a5a4e;border:1px solid #3a5a4e;border-radius:6px;padding:.45em 1.1em;cursor:pointer;color:#fff}
.btn-yes:focus-visible{outline:2px solid #3a5a4e;outline-offset:2px;box-shadow:0 0 0 4px rgba(58,90,78,.25)}
.btn-no:disabled,.btn-change:disabled,.btn-yes:disabled{opacity:.5;cursor:default}
.change-box{margin-top:.8em;text-align:right}
.change-box input{width:70%;padding:.45em;border:1px solid #d1d5db;border-radius:6px}
.change-box button{margin-left:.5em}
.foot{color:#6b7280;font-size:.85em;margin:1em 0 0}
.oops{color:#b91c1c}
.result{background:#fff;border:1px solid #e5e7eb;border-radius:14px;padding:1.2em 1.4em;margin-top:1em}
.result table{border-collapse:collapse;width:100%;margin:.6em 0}
.result th,.result td{border:1px solid #e5e7eb;padding:.3em .6em;text-align:left}
.result th{color:#6b7280;font-weight:600}
"""
