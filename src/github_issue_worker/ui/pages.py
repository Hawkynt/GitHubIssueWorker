"""The UI's pages as server-rendered HTML: no build step, no external assets, works offline."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from html import escape
from typing import Any, Literal

from pydantic import BaseModel

from github_issue_worker.adapters.transcript import Entry, transcript
from github_issue_worker.application.history import (
    RunRecord,
    SplitBy,
    activity,
    cumulative_by,
    daily_merged,
    kpis,
    model_ledger,
    once_per_run,
    resolve_times,
    weekly_mix,
)
from github_issue_worker.configuration import (
    AccountSettings,
    ClaudeCodePortableInstallation,
    Configuration,
    DefaultsSettings,
    ModelColorsSettings,
    OwnerSettings,
    RepositoryOverrides,
    RepositorySettings,
    WorkerSettings,
)
from github_issue_worker.domain.agent_options import effort_levels, known_models
from github_issue_worker.ui.charts import (
    FALLBACK,
    Span,
    cumulative_lines,
    donut,
    heatmap,
    horizontal_bars,
    ring_gauge,
    sparkline,
    stacked_areas,
    stacked_columns,
    timeline,
)
from github_issue_worker.ui.forms import (
    AREA_FIELDS,
    BLANK_AREA,
    HELP,
    REPOSITORY_FIELDS,
    FormField,
    area_name,
    display,
    fields_of,
    is_set,
    value_at,
)
from github_issue_worker.ui.hue_wheel import LABELS, hue_wheel
from github_issue_worker.ui.model import (
    LOG_TAIL,
    STEPS,
    ClaimView,
    IssueDetail,
    IssueView,
    RepositoryView,
    Snapshot,
    WorkerView,
)
from github_issue_worker.ui.model_colors import (
    GREY,
    OTHER,
    entity_series,
    lane_color,
    model_series,
)
from github_issue_worker.watch_list import is_covered, settings_for

STYLE = """
:root {
  --paper: #edf0f3; --sheet: #f7f9fb; --ink: #1b2430; --muted: #5a6775; --rule: #c8d0d9;
  --steel: #2e5c8a; --steel-soft: #d6e2ee; --amber: #80520d; --amber-soft: #f3e6cf;
  --brick: #a63d2f; --brick-soft: #f2dcd8; --done: #4d6b52;
  --changed: #fbf0bd; --changed-rule: #a8862a;
  --wait: #52606d; --wait-soft: #e2e5e8;
  color-scheme: light;
}
@media (prefers-color-scheme: dark) {
  :root {
    --paper: #141a21; --sheet: #1b232c; --ink: #e3e8ee; --muted: #9aa6b3; --rule: #33404d;
    --steel: #7fa8d1; --steel-soft: #23384d; --amber: #e0a44a; --amber-soft: #3a2f1c;
    --brick: #e07a6b; --brick-soft: #3b2420; --done: #8fb596;
    --wait: #b4bcc7; --wait-soft: #252b34;
    --changed: #3d3714; --changed-rule: #c9a83f; color-scheme: dark;
  }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--paper); color: var(--ink);
  font: 15px/1.5 system-ui, "Segoe UI", "Noto Sans", "Helvetica Neue", sans-serif; }
a { color: var(--steel); }
a:focus-visible, button:focus-visible, input:focus-visible, select:focus-visible,
textarea:focus-visible, summary:focus-visible { outline: 2px solid var(--steel); outline-offset: 2px; }
code, .mono { font-family: ui-monospace, "Cascadia Code", "Source Code Pro", monospace; font-size: 13px; }
.frame { display: grid; grid-template-columns: 13rem 1fr; min-height: 100vh; }
nav { border-right: 1px solid var(--rule); padding: 1.5rem 1rem; }
nav .who { font-weight: 650; margin-bottom: .25rem; }
nav .id { color: var(--muted); font-size: 13px; margin-bottom: 1.75rem; overflow-wrap: anywhere; }
nav a { display: block; padding: .4rem .6rem; border-radius: 4px; color: var(--ink);
  text-decoration: none; }
nav a[aria-current="page"] { background: var(--steel-soft); color: var(--steel); font-weight: 600; }
nav .pause-all { margin: -1rem 0 1.25rem; }
.drain { margin: 0 0 1.75rem; }
.paused-all { background: var(--amber-soft); color: var(--amber);
  border: 1px solid currentColor; padding: .6rem 1rem; border-radius: 4px; margin: 0 0 1rem; }
main { padding: 1.75rem 2.25rem 3rem; max-width: 70rem; }
h1 { font-size: 1.6rem; font-weight: 650; margin: 0 0 .25rem; letter-spacing: -.01em; }
.lede { color: var(--muted); margin: 0 0 1.75rem; max-width: 42rem; }
h2 { font-size: 1.1rem; margin: 2rem 0 .5rem; }
.lane { display: grid; grid-template-columns: 14rem 1fr auto; gap: 1.25rem; align-items: start;
  padding: 1.1rem 0; border-top: 1px solid var(--rule); border-left: 3px solid var(--lane, transparent);
  background: linear-gradient(90deg, color-mix(in srgb, var(--lane, transparent) 13%, transparent),
    transparent 55%); }
.lane:last-child { border-bottom: 1px solid var(--rule); }
.lane .name { font-weight: 650; font-size: 1.05rem; }
.lane .runs { color: var(--muted); font-size: 13.5px; }
.lane .model { display: inline-block; margin-top: .3rem; font-weight: 600; }
.issue { font-weight: 600; }
.issue .repo { color: var(--muted); font-weight: 400; }
.track { display: grid; grid-template-columns: repeat(6, 1fr); gap: 3px; margin: .65rem 0 .35rem;
  max-width: 36rem; }
.track span { font-size: 12px; color: var(--muted); padding-top: .4rem; border-radius: 2px;
  border-top: 5px solid var(--rule); }
.track span.past { border-top-color: var(--steel); color: var(--ink); }
.track span.now { border-top-color: var(--steel); color: var(--steel); font-weight: 650; }
.facts { color: var(--muted); font-size: 13.5px; }
.facts .mono { color: var(--ink); }
.quiet { color: var(--muted); }
.flag { display: inline-block; padding: .1rem .5rem; border-radius: 3px; font-size: 13px;
  font-weight: 600; }
.flag.feedback { background: var(--amber-soft); color: var(--amber); }
.flag.limited, .flag.paused { background: var(--wait-soft); color: var(--wait); }
.flag.idle { background: var(--steel-soft); color: var(--steel); }
.flag.pr { background: var(--steel-soft); color: var(--steel); font-weight: 600; }
.flag.conflict { background: var(--brick-soft); color: var(--brick); }
.track span.conflict { border-top-color: var(--brick); color: var(--brick); }
.track span.waiting { border-top-color: var(--wait); color: var(--wait); }
.track span.blocked { border-top-color: var(--brick); color: var(--brick); font-weight: 650; }
.run.waiting { background: var(--wait-soft); }
.lane.waiting { background-color: var(--wait-soft); border-radius: 8px;
  background-image: linear-gradient(90deg,
    color-mix(in srgb, var(--lane, transparent) 13%, transparent), transparent 55%); }
.lane.waiting .model { color: var(--wait); }
.flag.unavailable, .flag.failed, .flag.blocked { background: var(--brick-soft); color: var(--brick); }
.needs-you { margin: .2rem 0 .4rem; padding: .5rem .75rem; border-radius: 8px;
  border: 1px solid var(--brick); background: var(--brick-soft); color: var(--ink); }
.flag.working { background: var(--steel-soft); color: var(--steel); }
.actions { display: flex; gap: .4rem; flex-wrap: wrap; justify-content: flex-end; }
.nowrap { white-space: nowrap; }
.where { display: block; font-size: 13px; color: var(--muted); }
.where.local { color: var(--steel); }
td .actions { justify-content: flex-start; }
.log { list-style: none; margin: 0; padding: 0; max-width: 56rem; }
.log li { padding: .55rem 0; border-top: 1px solid var(--rule); }
.log .tool { font-family: ui-monospace, "Cascadia Code", "Source Code Pro", monospace; font-size: 13px; }
.log .tool strong { font-family: system-ui, sans-serif; font-size: 13px; color: var(--steel); margin-right: .5rem; }
.log pre { margin: .25rem 0 0; padding: .5rem .75rem; background: var(--sheet); border-radius: 4px;
  white-space: pre-wrap; overflow-wrap: anywhere; font-size: 12.5px; max-height: 18rem; overflow: auto; }
.log .thinking { color: var(--muted); }
.log .error { color: var(--brick); }
.log .done { font-weight: 600; }
.facts-grid { display: grid; grid-template-columns: max-content 1fr; gap: .35rem 1rem; margin: 0; }
.facts-grid dt { color: var(--muted); }
.facts-grid dd { margin: 0; overflow-wrap: anywhere; }
pre.journal { margin: 0; padding: .5rem .75rem; background: var(--sheet); border-radius: 4px;
  white-space: pre-wrap; overflow-wrap: anywhere; font-size: 12.5px; max-height: 28rem; overflow: auto; }
.holder { white-space: nowrap; }
.holder .quiet { display: block; font-size: 13px; }
a.button { display: inline-block; text-decoration: none; }
button, .button { font: inherit; font-size: 13.5px; padding: .35rem .8rem; border-radius: 4px;
  border: 1px solid var(--rule); background: var(--sheet); color: var(--ink); cursor: pointer; }
button.primary { background: var(--steel); border-color: var(--steel); color: #fff; }
button.danger { color: var(--brick); }
table { border-collapse: collapse; width: 100%; font-size: 14px; }
th { text-align: left; font-weight: 600; color: var(--muted); padding: .45rem .75rem .45rem 0;
  border-bottom: 1px solid var(--rule); }
td { padding: .55rem .75rem .55rem 0; border-bottom: 1px solid var(--rule); vertical-align: top; }
form.inline { display: flex; gap: .5rem; align-items: center; flex-wrap: wrap; margin: 1rem 0; }
input, select, textarea { font: inherit; font-size: 14px; padding: .35rem .5rem; color: var(--ink);
  background: var(--sheet); border: 1px solid var(--rule); border-radius: 4px; }
fieldset { border: 0; border-top: 1px solid var(--rule); margin: 1.5rem 0 0; padding: 1rem 0 0; }
legend { font-weight: 650; font-size: 1.05rem; padding: 0 .5rem 0 0; }
.field { display: grid; grid-template-columns: 15rem minmax(0, 24rem) 1fr; gap: .25rem 1rem;
  align-items: start; padding: .45rem 0; }
.field label { font-weight: 550; }
.field .help { color: var(--muted); font-size: 13px; }
.field .source { color: var(--muted); font-size: 12px; }
.field.segment .maker { font-weight: 550; }
.field.segment .pair { display: flex; flex-wrap: wrap; align-items: center; gap: .35rem .6rem; }
.field.segment .pair label { color: var(--muted); font-size: 13px; }
.field.segment .pair input { width: 5.5rem; }
.field.error input, .field.error select, .field.error textarea { border-color: var(--brick); }
input.changed, select.changed, textarea.changed { background: var(--changed);
  border-color: var(--changed-rule); }
input[type=checkbox].changed { outline: 2px solid var(--changed-rule); outline-offset: 1px; }
td.problem, p.problem { color: var(--brick); }
form.pick { display: flex; gap: .5rem; flex-wrap: wrap; margin: 0 0 .75rem; }
form.pick input { flex: 1 1 22rem; min-width: 0; }
.browser { border: 1px solid var(--rule); border-radius: 4px; padding: .5rem .75rem;
  margin: 0 0 .75rem; display: flex; flex-wrap: wrap; gap: .35rem; align-items: center; }
.browser p { flex-basis: 100%; margin: 0 0 .25rem; overflow-wrap: anywhere; }
.problems { background: var(--brick-soft); color: var(--brick); padding: .75rem 1rem;
  border-radius: 4px; margin: 0 0 1rem; }
.notice { background: var(--steel-soft); color: var(--steel); padding: .6rem 1rem;
  border-radius: 4px; margin: 0 0 1rem; }
details { margin-top: .5rem; }
summary { cursor: pointer; color: var(--steel); white-space: nowrap; }
.empty { padding: 2rem 0; color: var(--muted); }
@media (max-width: 760px) {
  .frame { grid-template-columns: 1fr; }
  nav { border-right: 0; border-bottom: 1px solid var(--rule); display: flex; gap: .5rem;
    flex-wrap: wrap; align-items: center; padding: .75rem 1rem; }
  nav .who, nav .id { margin: 0 1rem 0 0; }
  main { padding: 1.25rem 1rem 2rem; }
  .lane { grid-template-columns: 1fr; }
  .actions { justify-content: flex-start; }
  .field { grid-template-columns: 1fr; }
}
body.deck {
  --paper: #060b14; --sheet: #101a2a; --ink: #e9f0f8; --muted: #8c9cb2; --rule: #20304a;
  --steel: #6fb3e8; --steel-soft: #16304d; --amber: #e0a44a; --amber-soft: #3a2f1c;
  --brick: #e07a6b; --brick-soft: #3b2420; --done: #8fb596; --glow: #4aa3ff;
  --changed: #3d3714; --changed-rule: #c9a83f;


  --wait: #b4bcc7; --wait-soft: #252b34;
  color-scheme: dark; background: var(--paper); overflow-x: hidden;
}
body.deck::before { content: ""; position: fixed; inset: -20%; z-index: -2; pointer-events: none;
  background:
    radial-gradient(40% 35% at 25% 20%, #1d4f8a55, transparent 70%),
    radial-gradient(35% 30% at 80% 10%, #6a3fa344, transparent 70%),
    radial-gradient(45% 40% at 60% 90%, #0f6b5a33, transparent 70%);
  filter: blur(30px); }
body.deck::after { content: ""; position: fixed; inset: 0; z-index: -1; pointer-events: none;
  background-image: linear-gradient(#ffffff07 1px, transparent 1px),
    linear-gradient(90deg, #ffffff07 1px, transparent 1px);
  background-size: 48px 48px;
  mask-image: radial-gradient(ellipse 90% 70% at 50% 0%, #000 30%, transparent 85%); }
body.deck main { max-width: 118rem; }
body.deck nav { background: #050a12d0; backdrop-filter: blur(12px); border-right-color: #1a2840; }
body.deck nav a[aria-current="page"] { background: linear-gradient(90deg, #1d4f8a, #16304d00);
  color: #fff; box-shadow: inset 2px 0 0 var(--glow); }
body.deck h1 { font-size: clamp(1.8rem, 2.6vw, 2.6rem); font-weight: 250; letter-spacing: .02em;
  background: linear-gradient(90deg, #ffffff, #8cc6ff 60%, #b39bff); -webkit-background-clip: text;
  background-clip: text; color: transparent; }
.lost { position: sticky; top: env(safe-area-inset-top, 0px); z-index: 20; margin: 0; padding: .6rem 1rem;
  background: var(--brick-soft); color: var(--ink); border-bottom: 2px solid var(--brick);
  font-weight: 600; text-align: center; }
body.disconnected #live { opacity: .55; filter: grayscale(.6); transition: opacity .3s; }
body.disconnected .status .dot { background: var(--brick); box-shadow: 0 0 10px var(--brick); }
.status { display: flex; align-items: center; gap: .5rem; margin: -.4rem 0 .9rem; color: var(--muted);
  font-size: 13px; font-variant-numeric: tabular-nums; }
.status .dot { width: .55rem; height: .55rem; border-radius: 50%; background: #3ddc97;
  box-shadow: 0 0 10px #3ddc97; }
.status time { color: var(--ink); }
.readouts { display: grid; gap: .9rem;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 12rem), 1fr)); }
.readout, .panel { position: relative; min-width: 0; border-radius: 14px;
  background: linear-gradient(180deg, #13203599, #0c152499); backdrop-filter: blur(10px);
  border: 1px solid var(--rule);
  box-shadow: inset 0 1px 0 #ffffff0d, 0 24px 60px -30px #000c; }
.readout::before, .panel::before { content: ""; position: absolute; top: -1px; left: -1px;
  width: 18px; height: 18px; border-top: 2px solid var(--glow); border-left: 2px solid var(--glow);
  border-top-left-radius: 14px; opacity: .8; pointer-events: none; }
.readout::after, .panel::after { content: ""; position: absolute; bottom: -1px; right: -1px;
  width: 18px; height: 18px; border-bottom: 2px solid #b39bff; border-right: 2px solid #b39bff;
  border-bottom-right-radius: 14px; opacity: .6; pointer-events: none; }
.readout { padding: 1rem 1.2rem 1.1rem; overflow: hidden; }
.readout span { display: block; color: var(--muted); font-size: 13px; }
.readout b { display: block; font-weight: 200; font-size: clamp(2.2rem, 3.4vw, 3.3rem);
  line-height: 1.1; letter-spacing: -.03em; font-variant-numeric: tabular-nums;
  background: linear-gradient(180deg, #ffffff, #9fd0ff); -webkit-background-clip: text;
  background-clip: text; color: transparent; filter: drop-shadow(0 0 18px #4aa3ff66); }
.readout small { color: var(--muted); font-size: 12.5px; }
.readout .spark { display: block; width: 100%; max-width: 13rem; height: 2.1rem; margin-top: .2rem; }
.spark path { fill: none; stroke: var(--glow); stroke-width: 2; stroke-linejoin: round;
  filter: drop-shadow(0 0 4px #4aa3ff); }
.gauged { position: relative; display: flex; align-items: center; gap: .8rem; }
.gauge { width: 4.6rem; height: 4.6rem; flex: none; }
.gauge-track { fill: none; stroke: #1c2a40; stroke-width: 9; }
.gauge-fill { fill: none; stroke: var(--glow); stroke-width: 9;
  stroke-linecap: round; filter: drop-shadow(0 0 6px #4aa3ffaa); }
.deck-grid { display: grid; gap: .9rem; margin-top: .9rem;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 30rem), 1fr)); }
.panel { padding: 1.05rem 1.3rem 1.15rem; }
.panel.wide { grid-column: 1 / -1; }
.panel header { display: flex; flex-wrap: wrap; gap: .5rem 1rem; align-items: center;
  justify-content: space-between; }
.panel h2 { margin: 0; font-size: 1.05rem; font-weight: 550; letter-spacing: .01em;
  display: flex; align-items: center; gap: .55rem; }
.panel .sub { color: var(--muted); font-size: 13px; margin: .15rem 0 .7rem; }
fieldset.panel { margin: 0; padding: 1.05rem 1.3rem 1.15rem; min-inline-size: 0; }
fieldset.panel > legend { float: left; width: 100%; padding: 0; margin: 0 0 .5rem; font-size: 1.05rem;
  font-weight: 550; letter-spacing: .01em; display: flex; align-items: center; gap: .55rem; }
fieldset.panel > legend + * { clear: both; }
.panel h2::before, fieldset.panel > legend::before { content: ""; width: .5rem; height: .5rem;
  border-radius: 50%; flex: none; background: var(--glow); box-shadow: 0 0 10px var(--glow); }
.panel header form { margin: 0; }
.panel form.inline { margin: .2rem 0 0; }
.panel .empty { padding: .5rem 0; }
form.deck-grid > p { margin: 0; }
body.deck button, body.deck .button { background: #0c1626; border-color: #253956;
  transition: border-color .2s, box-shadow .2s; }
body.deck button:hover, body.deck .button:hover { border-color: var(--steel);
  box-shadow: 0 0 12px #4aa3ff33; }
body.deck button.primary { background: linear-gradient(180deg, #2a64a8, #1d4f8a);
  border-color: #3a78c0; color: #fff; box-shadow: 0 0 16px #4aa3ff44; }
body.deck button.danger { border-color: #4a2a2a; }
body.deck button.link { background: none; border: 0; box-shadow: none; }
input, select, textarea { max-width: 100%; }
.panel h3 { font-size: 13px; font-weight: 600; color: var(--muted); margin: 1rem 0 0; }
.panel .lane:last-child { border-bottom: 0; }
.panel .lane { border-top-color: #1a2840; }
.stack { display: grid; gap: .6rem; }
.run { display: grid; grid-template-columns: 7.5rem 1.1rem minmax(0, 1fr) auto; gap: .7rem;
  align-items: start; padding: .55rem .6rem; border-radius: 10px; background: #0a12204d;
  border: 1px solid #16233a; }
.run .inst { color: var(--muted); font-size: 12.5px; padding-top: .15rem; overflow-wrap: anywhere;
  font-family: ui-monospace, "Cascadia Code", "Source Code Pro", monospace; }
.run .actions { flex-wrap: nowrap; }
.load { color: var(--steel); font-size: 12.5px; }
.lane.remote .name { color: #b39bff; }
.square { display: block; width: 1.1rem; height: 1.1rem; border-radius: 4px; margin-top: .2rem;
  box-shadow: 0 0 14px currentColor; color: var(--c);
  background: color-mix(in srgb, var(--c) 60%, transparent); }
.square.free { border: 1.5px dashed #2a3c58; box-shadow: none; background: none; color: transparent; }
form.open { display: inline; }
button.link { background: none; border: 0; padding: 0; color: var(--steel); cursor: pointer;
  font-family: ui-monospace, "Cascadia Code", "Source Code Pro", monospace; font-size: 13px;
  text-decoration: underline; }
form.toggle label { display: inline-flex; align-items: center; gap: .4rem; font-size: 13px;
  color: var(--muted); cursor: pointer; }
form.toggle input { accent-color: #4aa3ff; }
.switches { display: flex; flex-wrap: wrap; gap: .5rem; }
.switch { display: inline-flex; border: 1px solid var(--rule); border-radius: 8px; overflow: hidden;
  background: #0a1220; }
.switch a { padding: .25rem .75rem; font-size: 13px; color: var(--muted); text-decoration: none;
  transition: background .2s, color .2s; }
.switch a + a { border-left: 1px solid var(--rule); }
.switch a:hover { color: var(--ink); }
.switch a[aria-current] { background: linear-gradient(180deg, #2a64a8, #1d4f8a); color: #fff;
  box-shadow: 0 0 16px #4aa3ff55; }
svg.chart { display: block; width: 100%; height: auto; overflow: visible; }
.chart .grid { stroke: #1b2a42; stroke-width: 1; }
.chart .tick { fill: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; }
.chart .row-name { fill: var(--ink); font-size: 12.5px; }
.chart .row-value { fill: var(--muted); font-size: 12.5px; font-variant-numeric: tabular-nums; }
.chart .bar { fill: var(--c, #3987e5); filter: drop-shadow(0 0 5px var(--c, #3987e5)); }
.chart .hit { fill: transparent; cursor: crosshair; }
.chart .hit:hover, .chart .hit:focus { fill: #ffffff0f; outline: none; }
.chart .seg, .chart .bar, .chart .arc, .chart .run-bar, .chart .cell { transition: filter .2s; }
.chart .arc:hover, .chart .arc:focus, .chart .run-bar:hover, .chart .run-bar:focus,
.chart .cell:hover { filter: brightness(1.35) drop-shadow(0 0 8px currentColor); outline: none; }
.chart .seg, .chart .arc, .chart .run-bar { fill: var(--c); color: var(--c); }
.donut { max-width: 15rem; margin: 0 auto; }
.donut-track { fill: none; stroke: #121d2e; stroke-width: 32; }
.donut-value { fill: var(--ink); font-size: 40px; font-weight: 200; font-variant-numeric: tabular-nums; }
.donut-caption { fill: var(--muted); font-size: 12px; }
.share { display: grid; grid-template-columns: minmax(10rem, 15rem) 1fr; gap: 1.2rem;
  align-items: center; }
.legend.tall { flex-direction: column; flex-wrap: nowrap; gap: .45rem; }
.legend.tall li { display: flex; align-items: center; }
.legend.tall b { margin-left: auto; padding-left: 1rem; color: var(--ink); font-weight: 500;
  font-variant-numeric: tabular-nums; }
.series-line { fill: none; stroke: var(--c); stroke-width: 2; stroke-linejoin: round;
  filter: drop-shadow(0 0 5px var(--c)); }
.chart .band { fill: var(--c); fill-opacity: .55; stroke: #0c1524; stroke-width: 2;
  stroke-linejoin: round; }
.chart .total-line { fill: none; stroke: #e8f1ff; stroke-width: 1.5; stroke-linejoin: round;
  filter: drop-shadow(0 0 5px #4aa3ff); }
.chart .dot { fill: transparent; }
.chart .dot:hover, .chart .dot:focus { fill: #6fb8ff; }
.head { fill: var(--c); stroke: #0c1524; stroke-width: 1.5; filter: drop-shadow(0 0 6px var(--c)); }
.timeline .lane-rule { stroke: #16233a; stroke-width: 16; stroke-linecap: round; }
.timeline .now { stroke: #b39bff; stroke-width: 1.5; stroke-dasharray: 3 4; }
.run-bar { filter: drop-shadow(0 0 5px currentColor); }
.run-bar.grouped { stroke: var(--ink); stroke-width: 1; stroke-dasharray: 2 2; }
.heat .cell { fill: #1a2638; }
.heat .cell.on { fill: #4aa3ff; fill-opacity: var(--level); }
.empty-plot .empty-text { fill: var(--muted); font-size: 14px; letter-spacing: .02em; }
.legend { list-style: none; display: flex; flex-wrap: wrap; gap: .3rem 1.1rem; padding: 0;
  margin: 0 0 .6rem; font-size: 13px; color: var(--muted); }
.key { display: inline-block; width: .7rem; height: .7rem; border-radius: 3px; margin-right: .45rem;
  vertical-align: -1px; background: var(--c); color: var(--c); box-shadow: 0 0 8px currentColor; }
.scroll { overflow-x: auto; }
.panel table { font-size: 13px; font-variant-numeric: tabular-nums; }
.panel th { border-bottom-color: #22324a; }
.panel td { border-bottom-color: #172438; }
.panel td.n, .panel th.n { text-align: right; }
.panel tr:hover td { background: #ffffff05; }
.combo { position: relative; min-width: 0; max-width: 100%; }
.combo [role=listbox] { position: absolute; z-index: 5; left: 0; right: 0; top: calc(100% + 4px);
  margin: 0; padding: .25rem; list-style: none; max-height: 16rem; overflow-y: auto;
  background: var(--sheet); border: 1px solid var(--rule); border-radius: 8px;
  box-shadow: 0 18px 40px -18px #000c; }
.combo [role=option] { padding: .35rem .55rem; border-radius: 5px; cursor: pointer; font-size: 14px;
  overflow-wrap: anywhere; }
.combo [role=option]:hover, .combo [role=option][aria-selected=true] { background: var(--steel-soft);
  color: var(--steel); }
.panel:has(.combo) { z-index: 2; }
#tip { position: fixed; z-index: 10; pointer-events: none; max-width: 24rem; padding: .4rem .7rem;
  background: #07101cf2; color: var(--ink); border: 1px solid #2a4a74; border-radius: 8px;
  font-size: 12.5px; box-shadow: 0 0 24px #4aa3ff33, 0 10px 30px #000a; backdrop-filter: blur(6px); }
@media (max-width: 760px) {
  .share { grid-template-columns: 1fr; }
  .run { grid-template-columns: 1.1rem minmax(0, 1fr); }
  .run .inst { grid-column: 1 / -1; }
  .run .actions { grid-column: 2; flex-wrap: wrap; }
}
@media (prefers-reduced-motion: no-preference) {
  body.deck::before { animation: aurora 38s ease-in-out infinite alternate; }
  @keyframes aurora { 50% { transform: translate(4%, 3%) rotate(6deg) scale(1.08); }
    100% { transform: translate(-3%, 2%) rotate(-4deg) scale(1.04); } }
  body.boot .readout, body.boot .panel { animation: materialise .9s cubic-bezier(.2, .8, .2, 1) both;
    animation-delay: calc(var(--i, 0) * 90ms); }
  body.boot .deck-grid > :nth-child(1) { --i: 4; } body.boot .deck-grid > :nth-child(2) { --i: 5; }
  body.boot .deck-grid > :nth-child(3) { --i: 6; } body.boot .deck-grid > :nth-child(4) { --i: 7; }
  body.boot .deck-grid > :nth-child(5) { --i: 7.5; } body.boot .deck-grid > :nth-child(6) { --i: 8; }
  body.boot .deck-grid > :nth-child(7) { --i: 8.5; } body.boot .deck-grid > :nth-child(n+8) { --i: 9; }
  @keyframes materialise { from { opacity: 0; transform: translateY(18px) scale(.985);
    filter: blur(6px); } }
  body.boot .readouts::after { content: ""; position: fixed; inset: 0; pointer-events: none;
    background: linear-gradient(90deg, transparent, #6fb8ff22, transparent); width: 30%;
    animation: sweep 1.6s .2s ease-out both; }
  @keyframes sweep { from { transform: translateX(-100%); } to { transform: translateX(400%);
    opacity: 0; } }
  .boot .chart .seg { transform-box: fill-box; transform-origin: bottom;
    animation: rise .8s cubic-bezier(.2, .8, .2, 1) both;
    animation-delay: calc(.5s + var(--i, 0) * 16ms); }
  .boot .chart .bar, .boot .chart .run-bar { transform-box: fill-box; transform-origin: left;
    animation: reach .9s cubic-bezier(.2, .8, .2, 1) both;
    animation-delay: calc(.6s + var(--i, 0) * 60ms); }
  .boot .chart .arc { transform-box: view-box; transform-origin: center;
    animation: unfold 1s cubic-bezier(.2, .8, .2, 1) both;
    animation-delay: calc(.6s + var(--i, 0) * 110ms); }
  .boot .chart .cell { animation: appear .5s ease-out both;
    animation-delay: calc(.6s + var(--i, 0) * 4ms); }
  .boot .series-line { stroke-dasharray: 1; animation: draw 1.8s .6s ease-in-out both; }
  .boot .gauge-fill { animation: fill 1.6s .5s cubic-bezier(.3, .7, .2, 1) both; }
  .boot .spark path { stroke-dasharray: 600; animation: spark 1.6s .4s ease-out both; }
  @keyframes rise { from { transform: scaleY(0); } }
  @keyframes reach { from { transform: scaleX(0); } }
  @keyframes unfold { from { transform: rotate(-40deg) scale(.6); opacity: 0; } }
  @keyframes appear { from { opacity: 0; } }
  @keyframes draw { from { stroke-dashoffset: 1; } to { stroke-dashoffset: 0; } }
  @keyframes fill { from { stroke-dasharray: 0 var(--length); } }
  @keyframes spark { from { stroke-dashoffset: 600; } to { stroke-dashoffset: 0; } }
  .run-bar.live { animation: breathe 1.8s ease-in-out infinite; }
  @keyframes breathe { 50% { filter: brightness(1.5) drop-shadow(0 0 12px currentColor); } }
  .square:not(.free) { animation: glow 2.6s ease-in-out infinite; }
  @keyframes glow { 50% { box-shadow: 0 0 22px currentColor, 0 0 4px currentColor; } }
  .panel h2::before, fieldset.panel > legend::before { animation: blink 3s ease-in-out infinite; }
  .status .dot { animation: blink 1.6s ease-in-out infinite; }
  .flag.blocked { animation: blink 1.4s ease-in-out infinite; }
  @keyframes blink { 50% { opacity: .35; } }
}
@media (prefers-reduced-motion: no-preference) {
  .track span.now:not(.conflict):not(.waiting):not(.blocked) {
    animation: beat 2.4s ease-in-out infinite; }
  @keyframes beat {
    0%, 100% { box-shadow: inset 0 10px 12px -8px #4aa3ff99; text-shadow: none;
      background-color: #4aa3ff0d; }
    50% { border-top-color: #e2f2ff; color: #e2f2ff; background-color: #4aa3ff40;
      box-shadow: inset 0 18px 22px -6px #4aa3ff, 0 0 22px 0 #4aa3ffcc;
      text-shadow: 0 0 10px #4aa3ff, 0 0 3px #ffffff; } }
  .track span.blocked, .track span.conflict { animation: alarm .6s ease-in-out infinite; }
  @keyframes alarm {
    0%, 100% { box-shadow: inset 0 8px 10px -8px var(--brick); text-shadow: none;
      background-color: #e07a6b14; }
    50% { border-top-color: #ffb0a5; color: #ffd2cb; background-color: #e07a6b55;
      box-shadow: inset 0 14px 18px -8px var(--brick), 0 0 20px -2px var(--brick);
      text-shadow: 0 0 8px var(--brick), 0 0 2px #ffffff; } }
}
"""

UNSAVED = """
<script>
(() => {
  const form = document.querySelector("form[data-unsaved]");
  if (!form) return;
  const current = (control) =>
    control.type === "checkbox" ? String(control.checked) : control.value.replace(/\\r\\n/g, "\\n");
  const mark = () => {
    for (const control of form.querySelectorAll("[data-saved]"))
      control.classList.toggle("changed", current(control) !== control.dataset.saved);
  };
  form.addEventListener("input", mark);
  form.addEventListener("change", mark);
  mark();
})();
</script>
"""
"""Marks every control of a ``data-unsaved`` form whose value differs from its ``data-saved``."""

LIVE = """
<script>
(() => {
  const live = document.getElementById("live");
  if (!live) return;
  // Times tick against the manager's clock, carried by data-now in every fragment.
  let offset = 0;
  const sync = () => {
    const marks = live.querySelectorAll("[data-now]");
    if (marks.length) offset = Date.parse(marks[marks.length - 1].dataset.now) - Date.now();
  };
  const pad = (value) => String(value).padStart(2, "0");
  const format = (ms) => {
    const total = Math.max(Math.floor(ms / 1000), 0);
    const d = Math.floor(total / 86400), h = Math.floor(total / 3600) % 24;
    const m = Math.floor(total / 60) % 60, s = total % 60;
    if (d) return `${d}d ${h}h`;
    if (h) return `${h}h ${pad(m)}m`;
    if (m) return `${m}m ${pad(s)}s`;
    return `${s}s`;
  };
  const tick = () => {
    const now = Date.now() + offset;
    for (const node of live.querySelectorAll("[data-since]"))
      node.textContent = format(now - Date.parse(node.dataset.since));
    for (const node of live.querySelectorAll("[data-until]")) {
      const left = Date.parse(node.dataset.until) - now;
      node.textContent = left > 0 ? format(left) : "a moment";
    }
    for (const node of live.querySelectorAll("[data-clock]"))
      node.textContent = new Date(now).toISOString().slice(11, 19);
  };
  sync();
  tick();
  setInterval(tick, 1000);
  // Refresh in the background: at once when the manager reports a change, and every 15 s anyway.
  let busy = false;
  // Fresh nodes swapped in while the deck boots would boot again: refresh once it has booted.
  let waiting = false;
  document.addEventListener("booted", () => { if (waiting) { waiting = false; refresh(); } });
  const refresh = async () => {
    if (document.body.classList.contains("boot")) { waiting = true; return; }
    if (busy || document.hidden || live.contains(document.activeElement)) return;
    busy = true;
    try {
      const open = [...live.querySelectorAll("details")].map((node) => node.open);
      const query = new URLSearchParams(location.search);
      query.set("fragment", "1");
      const response = await fetch(location.pathname + "?" + query);
      if (!response.ok) return;
      live.innerHTML = await response.text();
      const details = live.querySelectorAll("details");
      if (details.length === open.length) details.forEach((node, i) => (node.open = open[i]));
      sync();
      tick();
    } catch (error) {
      // the manager is restarting; the next attempt picks it up again
    } finally {
      busy = false;
    }
  };
  // Ask every 3 s whether anything changed; refresh at once if so, and every 15 s anyway.
  // When the manager does not answer, the page says so instead of showing old state as live.
  let digest = "";
  let lostSince = null;
  const banner = document.createElement("p");
  banner.className = "lost";
  banner.setAttribute("role", "alert");
  banner.hidden = true;
  document.body.prepend(banner);
  const lost = () => {
    if (lostSince === null) lostSince = new Date(Date.now() + offset);
    banner.textContent = "The manager is not answering. What you see is how it was at " +
      lostSince.toISOString().slice(11, 19) + " UTC; this page reconnects by itself.";
    banner.hidden = false;
    document.body.classList.add("disconnected");
  };
  const found = () => {
    const wasLost = lostSince !== null;
    lostSince = null;
    banner.hidden = true;
    document.body.classList.remove("disconnected");
    if (wasLost) refresh();
  };
  const changed = async () => {
    if (document.hidden) return;
    try {
      const response = await fetch("/events", { cache: "no-store" });
      if (!response.ok) return lost();
      const now = await response.text();
      found();
      if (digest && now !== digest) refresh();
      digest = now;
    } catch (error) {
      lost();
    }
  };
  changed();
  setInterval(changed, 3000);
  setInterval(refresh, 15000);
  document.addEventListener("visibilitychange", () => document.hidden || refresh());
})();
</script>
"""

TIPS = """
<div id=tip hidden role=status></div>
<script>
(() => {
  const tip = document.getElementById("tip");
  const show = (target, x, y) => {
    tip.textContent = target.dataset.tip;
    tip.hidden = false;
    const width = tip.offsetWidth, height = tip.offsetHeight;
    tip.style.left = Math.max(8, Math.min(x + 14, innerWidth - width - 8)) + "px";
    tip.style.top = Math.max(8, y - height - 12) + "px";
  };
  document.addEventListener("pointermove", (event) => {
    const target = event.target.closest && event.target.closest("[data-tip]");
    if (target) show(target, event.clientX, event.clientY); else tip.hidden = true;
  });
  document.addEventListener("focusin", (event) => {
    const target = event.target.closest && event.target.closest("[data-tip]");
    if (!target) { tip.hidden = true; return; }
    const box = target.getBoundingClientRect();
    show(target, box.left + box.width / 2, box.top);
  });
  const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (!still) {
    for (const node of document.querySelectorAll("[data-count]")) {
      const target = Number(node.dataset.count), suffix = node.dataset.suffix || "";
      const began = performance.now() + 300;
      const tick = (now) => {
        const t = Math.min(Math.max((now - began) / 1400, 0), 1);
        node.textContent = Math.round(target * (1 - Math.pow(1 - t, 3))) + suffix;
        if (t < 1) requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
    }
  }
  setTimeout(() => {
    document.body.classList.remove("boot");
    document.dispatchEvent(new Event("booted"));
  }, still ? 0 : 3200);
  // A switch or a toggle redraws only its own panel: fetch the view, swap that panel, keep the
  // URL in step.
  const swap = async (panel, query, fallback) => {
    history.replaceState(null, "", location.pathname + "?" + query);
    query.set("fragment", "1");
    const response = await fetch(location.pathname + "?" + query);
    if (!response.ok) { location.href = fallback; return; }
    const fresh = new DOMParser().parseFromString(await response.text(), "text/html")
      .getElementById(panel.id);
    if (!fresh) return;
    if (!still) fresh.classList.add("boot");
    panel.replaceWith(fresh);
    setTimeout(() => fresh.classList.remove("boot"), 2400);
  };
  const viewQuery = (field, target) => {
    const query = new URLSearchParams(location.search);
    // Keep other panels' current choices; their links/forms may predate an in-place swap.
    for (const key of ["by", "days", "time"]) {
      if (!query.has(key)) query.set(key, target.get(key));
    }
    const value = target.get(field);
    if (value === null) query.delete(field); else query.set(field, value);
    query.delete("fragment");
    return query;
  };
  document.addEventListener("click", (event) => {
    const link = event.target.closest && event.target.closest(".switch a");
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const panel = link.closest("section[id]");
    if (!panel) return;
    event.preventDefault();
    const query = viewQuery(link.closest(".switch").dataset.field, new URLSearchParams(link.search));
    swap(panel, query, location.pathname + "?" + query);
  });
  document.addEventListener("change", (event) => {
    const form = event.target.closest && event.target.closest("form.toggle");
    const panel = form && form.closest("section[id]");
    if (!panel) return;
    const query = viewQuery("total", new URLSearchParams(new FormData(form)));
    swap(panel, query, form.action + "?" + query);
  });
})();
</script>
"""
"""One tooltip for every chart mark that carries ``data-tip``, by pointer and by keyboard."""

SUGGEST = """
<script>
(() => {
  const box = document.getElementById("repository");
  const list = document.getElementById("repository-list");
  if (!box || !list) return;
  let items = [], kind = "owner", active = -1, asked = 0, timer = 0;
  const value = (item) => (kind === "owner" ? item + "/" : item);
  const close = () => {
    list.hidden = true;
    active = -1;
    box.setAttribute("aria-expanded", "false");
    box.removeAttribute("aria-activedescendant");
  };
  const render = () => {
    if (!items.length) { close(); return; }
    list.replaceChildren(...items.map((item, index) => {
      const option = document.createElement("li");
      option.id = "repository-option-" + index;
      option.dataset.index = index;
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", String(index === active));
      option.textContent = value(item);
      return option;
    }));
    list.hidden = false;
    box.setAttribute("aria-expanded", "true");
    if (active < 0) box.removeAttribute("aria-activedescendant");
    else {
      box.setAttribute("aria-activedescendant", "repository-option-" + active);
      list.children[active].scrollIntoView({ block: "nearest" });
    }
  };
  // The newest question wins: an older answer arriving late is dropped.
  const ask = async () => {
    const mine = ++asked;
    let found;
    try {
      const response = await fetch("/repositories/suggest?q=" + encodeURIComponent(box.value));
      if (!response.ok) return;
      found = await response.json();
    } catch { return; }
    if (mine !== asked || document.activeElement !== box) return;
    items = found.items;
    kind = found.kind;
    active = -1;
    render();
  };
  // An owner completes to "owner/" and goes on to its repositories.
  const pick = (index) => {
    const owner = kind === "owner";
    box.value = value(items[index]);
    close();
    if (owner) ask(); else asked++;
  };
  box.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(ask, 120); });
  box.addEventListener("focus", ask);
  box.addEventListener("blur", () => { asked++; close(); });
  box.addEventListener("keydown", (event) => {
    if (list.hidden) {
      if (event.key === "ArrowDown") { event.preventDefault(); ask(); }
      return;
    }
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      active += event.key === "ArrowDown" ? 1 : -1;
      if (active >= items.length) active = 0;
      if (active < 0) active = items.length - 1;
      render();
    } else if ((event.key === "Enter" || event.key === "Tab") && active >= 0) {
      event.preventDefault();
      pick(active);
    } else if (event.key === "Escape") {
      event.preventDefault();
      asked++;
      close();
    }
  });
  list.addEventListener("mousedown", (event) => {
    const option = event.target.closest("[role=option]");
    if (!option) return;
    event.preventDefault();
    pick(Number(option.dataset.index));
  });
})();
</script>
"""
"""Completes the add box: owners, then after the slash that owner's repositories (F14.16)."""

PAGES = (
    ("/", "Issues"),
    ("/workers", "Cockpit"),
    ("/repositories", "Repositories"),
    ("/fleet", "Fleet"),
    ("/settings", "Settings"),
)


def e(value: object) -> str:
    return escape("" if value is None else str(value))


def span(delta: timedelta) -> str:
    minutes = int(abs(delta).total_seconds()) // 60
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def ticking(moment: datetime, now: datetime) -> str:
    """A time since or until ``moment`` that the page's script keeps counting, second by second."""
    stamp = moment.isoformat()
    if moment > now:
        return f'<time datetime="{stamp}" data-until="{stamp}">{span(moment - now)}</time>'
    return f'<time datetime="{stamp}" data-since="{stamp}">{span(now - moment)}</time>'


def when_live(moment: datetime, now: datetime) -> str:
    future = moment > now
    relative = f"in {ticking(moment, now)}" if future else f"{ticking(moment, now)} ago"
    return f"{moment:%Y-%m-%d %H:%M} UTC ({relative})"


def _clock(now: datetime) -> str:
    """The manager's time when the fragment was made, for the ticking times in it."""
    return f'<i hidden data-now="{now.isoformat()}"></i>'


def when(moment: datetime, now: datetime) -> str:
    relative = f"in {span(moment - now)}" if moment > now else f"{span(now - moment)} ago"
    return f"{moment:%Y-%m-%d %H:%M} UTC ({relative})"


def _out(href: str, text: str, attributes: str = "") -> str:
    """A link that leaves the UI: it opens in a new tab and leaves the UI where it was (F14.17)."""
    return f'<a href="{e(href)}" target="_blank" rel="noopener noreferrer"{attributes}>{text}</a>'


def page(
    title: str,
    path: str,
    snapshot_id: str,
    body: str,
    live: bool = False,
    paused: bool = False,
    draining: bool = False,
) -> str:
    links = "".join(
        f'<a href="{href}"{" aria-current=page" if href == path else ""}>{name}</a>'
        for href, name in PAGES
    )
    if paused:
        control = (
            '<form method=post action="/resume" class=pause-all>'
            "<button class=primary>Resume</button></form>"
        )
        body = (
            "<p class=paused-all role=status><strong>Paused.</strong> The manager polls and "
            "shows, but nothing is claimed, labelled or started until you resume it.</p>" + body
        )
    else:
        control = (
            '<form method=post action="/pause" class=pause-all>'
            '<button title="Claim, label and start nothing until resumed">Pause all</button>'
            "</form>"
        )
    if draining:
        body = (
            "<p class=paused-all role=status><strong>Finishing.</strong> Nothing new is started; "
            "the manager exits once the running work is done.</p>" + body
        )
    return (
        "<!doctype html><html lang=en><head><meta charset=utf-8>"
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{e(title)}: GitHubIssueWorker</title><style>{STYLE}</style></head>"
        + "<body class='deck boot'><div class=frame>"
        f"<nav><div class=who>GitHubIssueWorker</div>"
        f"<div class=id>manager {e(snapshot_id)}</div>{control}{links}</nav>"
        f"<main>{body}</main></div>{LIVE if live else ''}{TIPS}</body></html>"
    )


# --- workers -------------------------------------------------------------------------------------


def _track(
    step: str | None, merge_conflict: bool = False, waiting: bool = False, blocked: str = ""
) -> str:
    position = STEPS.index(step) if step in STEPS else -1
    cells = []
    for index, name in enumerate(STEPS):
        css = "now" if index == position else "past" if index < position else ""
        title = ""
        # One chip is active: the current step. Whatever needs the user marks it, and only it.
        reasons = [
            *(["Merge conflict"] if merge_conflict else []),
            *([f"Blocked: {blocked}"] if blocked else []),
        ]
        if index == position and reasons:
            marks = [*(["conflict"] if merge_conflict else []), *(["blocked"] if blocked else [])]
            css = " ".join([css, *marks])
            title = f' title="{e("; ".join(reasons))}"'
        elif index == position and waiting:
            css = (css + " waiting").strip()
        current = ' aria-current="step"' if index == position else ""
        cells.append(f'<span class="{css}"{current}{title}>{name}</span>')
    return f'<div class=track role=list aria-label="Steps">{"".join(cells)}</div>'


def _issue_link(repository: str, number: int, title: str | None, body: str) -> str:
    tip = f' data-tip="{e(body[:400])}"' if body else ""
    return _out(f"https://github.com/{repository}/issues/{number}", f"#{number} {e(title)}", tip)


@dataclass(frozen=True, slots=True)
class Palette:
    """The colours one cockpit view draws with, and the settings the model colours came from."""

    entities: Mapping[str, str]
    """Colour per entity of a split — a repository, an agent — by its first appearance."""
    models: Mapping[str, str]
    """Colour per model name, as every chart and lane wears it (F14.19)."""
    model_colors: ModelColorsSettings

    def lane(self, model: str | None, agent_kind: str) -> str:
        """A crew lane wears its model, else the default hue of the segment of its kind's maker."""
        return lane_color(model, agent_kind, self.models, self.model_colors)


def _run(
    color: str, issue: str, track: str, facts: Iterable[str], label: str = "", actions: str = ""
) -> str:
    """One issue held: the instance, its repository's coloured square, the issue, the track."""
    return (
        f"<div class=run><span class=inst>{e(label)}</span>"
        f'<i class=square style="--c:{color}" aria-hidden=true></i><div>'
        f"<div class=issue>{issue}</div>{track}<div class=facts>{', '.join(facts)}</div></div>"
        f"<div class=actions>{actions}</div></div>"
    )


def _free(text: str, label: str = "") -> str:
    return (
        f"<div class=run><span class=inst>{e(label)}</span>"
        f'<i class="square free" aria-hidden=true></i><div>{text}</div><div></div></div>'
    )


def _who(
    name: str, detail: str, model: str | None, unknown: str = "model shown after its first run"
) -> str:
    return f"<div class=name>{e(name)}</div><div class=runs>{detail}</div>" + (
        f"<div class=model>{e(model)}</div>"
        if model and model != "-"
        else f"<div class=quiet>{unknown}</div>"
    )


def _instance(
    worker: WorkerView,
    now: datetime,
    issues: Mapping[tuple[str, int], IssueView],
    palette: Palette,
) -> str:
    """One sub-row: what this instance of the worker is doing, with its own log and stop."""
    label = worker.name
    waiting = worker.state in UNABLE
    if worker.state != "unavailable" and worker.issue is not None and worker.repository:
        name = e(worker.name)
        facts = []
        if worker.branch:
            facts.append(
                f'<form method=post action="/workers/{name}/open" class=open>'
                f'<button class=link title="Open {e(worker.worktree)} in the file manager">'
                f"{e(worker.branch)}</button></form>"
            )
        if worker.since:
            facts.append(f"for {ticking(worker.since, now)}")
        known = issues.get((worker.repository, worker.issue))
        issue = f"<span class=repo>{e(worker.repository)}</span> " + _issue_link(
            worker.repository, worker.issue, worker.issue_title, known.body if known else ""
        )
        if worker.blocker:
            facts.insert(
                0,
                f'<span class="flag blocked">Blocked</span> {e(worker.blocker)}'
                + (f" {_out(worker.blocker_url, 'on GitHub')}" if worker.blocker_url else ""),
            )
        approve = (
            f'<form method=post action="/workers/{name}/approve-ci"><button class=primary '
            f'title="Approve the waiting CI runs of this pull request">Approve CI</button></form>'
            if worker.blocker
            else ""
        )
        actions = approve + (
            f'<a class=button href="/workers/{name}/log">Log</a>'
            f'<form method=post action="/workers/{name}/stop"><button class=danger '
            f'title="Kill the agent, give the issue back and pause {name}">Stop &amp; release</button></form>'
        )
        if worker.state != "working":
            actions = ""
        if worker.state == "limited":
            facts.append(_limit_status(worker, now))
        elif worker.state == "paused":
            facts.append('<span class="flag paused">Paused</span>')
            if worker.reason:
                facts.append(e(worker.reason))
            if worker.limited_until:
                facts.append(f"resets {when_live(worker.limited_until, now)}")
        if worker.merge_conflict:
            facts.append('<span class="flag conflict">Merge conflict</span>')
        result = _run(
            palette.entities.get(worker.repository, FALLBACK),
            issue,
            _track(worker.step, worker.merge_conflict, waiting, worker.blocker),
            facts,
            label,
            actions,
        )
        return result.replace("class=run", 'class="run waiting"', 1) if waiting else result
    if worker.state == "limited":
        return _free(_limit_status(worker, now), label).replace(
            "class=run", 'class="run waiting"', 1
        )
    if worker.state == "unavailable":
        return _free(
            f'<span class="flag unavailable">Unavailable</span> <span class=quiet>{e(worker.reason)}</span>',
            label,
        ).replace("class=run", 'class="run waiting"', 1)
    if worker.state == "paused":
        return _free(
            '<span class="flag paused">Paused</span> <span class=quiet>takes no new issue</span>',
            label,
        ).replace("class=run", 'class="run waiting"', 1)
    # Idle is ready to work: no gray, which is kept for workers that cannot work.
    return _free(
        '<span class="flag idle">Idle</span> <span class=quiet>waiting for an issue.</span>', label
    )


def _agent_row(
    instances: Sequence[WorkerView],
    now: datetime,
    issues: Mapping[tuple[str, int], IssueView],
    palette: Palette,
) -> str:
    """A configured worker with one sub-row per instance its account lets run at once."""
    first = instances[0]
    group = e(first.worker)
    running = sum(1 for instance in instances if instance.state == "working")
    model = next((i.model for i in instances if i.model and i.model != "-"), first.model)
    version = next((i.version for i in instances if i.version), "")
    login_ends = next((i.login_ends for i in instances if i.login_ends), None)
    who = _who(
        first.worker,
        f"{e(first.agent)} on account <span class=nowrap>{e(first.account)}</span>"
        + (
            f'<br><span class=load title="What its installation answers --version with">'
            f"{e(version)}</span>"
            if version
            else f"<br><span class=load>{running} of {len(instances)} running</span>"
        )
        + (
            f'<br><span class="flag feedback" title="Sign in again with this installation before then">'
            f"Login ends</span> {when_live(login_ends, now)}"
            if login_ends
            else ""
        ),
        model,
    )
    paused = all(instance.state == "paused" for instance in instances)
    toggle = "resume" if paused else "pause"
    actions = (
        f'<form method=post action="/workers/{group}/{toggle}"><button>{toggle.capitalize()}</button></form>'
        f'<a class=button href="/workers/{group}">Edit</a>'
    )
    rows = "".join(_instance(instance, now, issues, palette) for instance in instances)
    waiting = all(i.state in UNABLE for i in instances)
    wear = palette.lane(model if model and model != "-" else None, first.agent_kind)
    return (
        f'<div class="lane{" waiting" if waiting else ""}" style="--lane:{wear}" '
        f'role=group aria-label="{group}"><div>{who}</div>'
        f"<div class=stack>{rows}</div><div class=actions>{actions}</div></div>"
    )


UNABLE = ("paused", "limited", "unavailable")
"""States in which a worker cannot work: only these are drawn gray. Idle means ready."""


def _limit_status(worker: WorkerView, now: datetime) -> str:
    reset = (
        f"resets {when_live(worker.limited_until, now)}"
        if worker.limited_until
        else "reset unknown"
    )
    return (
        '<span class="flag limited">Usage limit</span> '
        + f"<span class=quiet>{e(worker.reason)} {reset}</span>"
    )


def _remote_row(
    claims: Sequence[ClaimView],
    now: datetime,
    issues: Mapping[tuple[str, int], IssueView],
    palette: Palette,
) -> str:
    """Issues other managers hold: the same squares, branches on GitHub, and no controls."""
    rows = []
    models: list[str] = []
    for claim in claims:
        known = issues.get((claim.repository, claim.issue))
        issue = f"<span class=repo>{e(claim.repository)}</span> " + _issue_link(
            claim.repository, claim.issue, known.title if known else "", known.body if known else ""
        )
        manager, _, worker = claim.holder.partition("/")
        # the holder's manager writes its model into the claim; older claims carry none
        model = claim.model or (known.model if known and known.model != "-" else "") or ""
        facts = [
            f"{e(worker)} on <span class=nowrap>{e(manager)}</span>"
            + (f", {e(model)}" if model else ""),
            _out(f"https://github.com/{claim.repository}/tree/{claim.branch}", e(claim.branch)),
            f"renewed {ticking(claim.renewed, now)} ago",
        ]
        if claim.paused_until:
            facts.insert(
                0,
                f'<span class="flag paused">Paused</span> until {when_live(claim.paused_until, now)}',
            )
        if claim.wait_reason:
            facts.append(e(claim.wait_reason))
        if claim.merge_conflict:
            facts.append('<span class="flag conflict">Merge conflict</span>')
        row = _run(
            palette.entities.get(claim.repository, FALLBACK),
            issue,
            _track(claim.step, claim.merge_conflict, claim.state == "paused"),
            facts,
            manager,
        )
        rows.append(
            row.replace("class=run", 'class="run waiting"', 1) if claim.state == "paused" else row
        )
        if model:
            models.append(model)
    managers = len({claim.holder.partition("/")[0] for claim in claims})
    who = _who(
        "Remote",
        f"{len(claims)} {'issue' if len(claims) == 1 else 'issues'} held by "
        f"{managers} other {'manager' if managers == 1 else 'managers'}",
        None,
        "watched, not steered from here",
    )
    wear = palette.lane(models[0] if models else None, "")
    return (
        f'<div class="lane remote{" waiting" if all(c.state == "paused" for c in claims) else ""}" '
        f'style="--lane:{wear}" role=group aria-label="Remote">'
        f"<div>{who}</div><div class=stack>{''.join(rows)}</div><div></div></div>"
    )


def _worker_actions(worker: WorkerView, with_log: bool = True) -> str:
    """Log, pause or resume, and stop & release: what can be done to a local worker."""
    name = e(worker.name)
    toggle = "resume" if worker.state == "paused" else "pause"
    actions = []
    if worker.state == "working" and with_log:
        actions.append(f'<a class=button href="/workers/{name}/log">Log</a>')
    actions.append(
        f'<form method=post action="/workers/{name}/{toggle}"><button>{toggle.capitalize()}</button></form>'
    )
    if worker.state == "working":
        actions.append(
            f'<form method=post action="/workers/{name}/stop"><button class=danger '
            f'title="Kill the agent, give the issue back and pause {name}">Stop &amp; release</button></form>'
        )
    return "".join(actions)


TotalView = Literal["lines", "stacked"]
"""How the running total of merges is drawn: a line per model, or the models stacked."""
FlightView = Literal["compressed", "day", "week", "month", "all"]


@dataclass(frozen=True, slots=True)
class CockpitView:
    """What the cockpit's charts are split by and how far back they look."""

    by: SplitBy = "model"
    days: int = 30
    time: SplitBy = "model"
    total: TotalView = "lines"
    flight: FlightView = "compressed"

    def link(self, **change: object) -> str:
        values: dict[str, object] = {
            "by": self.by,
            "days": self.days,
            "time": self.time,
            "total": self.total,
            "flight": self.flight,
            **change,
        }
        if values["total"] == "lines":
            del values["total"]  # the default view keeps the links it always had
        if values["flight"] == "compressed":
            del values["flight"]
        return "?" + "&amp;".join(f"{key}={value}" for key, value in values.items())


SPLITS: tuple[tuple[SplitBy, str], ...] = (
    ("model", "Model"),
    ("agent", "Agent"),
    ("repository", "Repository"),
)
WINDOWS = (30, 90, 180)
DEFAULT_VIEW = CockpitView()


def _key_of(record: RunRecord, by: SplitBy) -> str:
    return {"model": record.model, "agent": record.agent, "repository": record.repository}[by]


def _palette(
    history: Sequence[RunRecord], by: SplitBy, model_colors: ModelColorsSettings
) -> Palette:
    """The colours of one split, worked out over the whole history so no view repaints an entity."""
    names = (
        [model for record in history for model in record.models_used]
        if by == "model"
        else [_key_of(record, by) for record in history]
    ) + [OTHER]
    entities = model_series(names, model_colors) if by == "model" else entity_series(names)
    entities[OTHER] = GREY
    return Palette(entities=entities, models=entities, model_colors=model_colors)


def _crew_palette(
    snapshot: Snapshot, models: Mapping[str, str], settings: ModelColorsSettings
) -> Palette:
    """The crew's colours: every repository a square can wear, and the models the lanes wear."""
    names = [repository.name for repository in snapshot.repositories] + [
        claim.repository for claim in snapshot.claims
    ]
    return Palette(entities=entity_series(names), models=models, model_colors=settings)


def _switch(
    label: str, view: CockpitView, field: str, choices: Iterable[tuple[object, str]]
) -> str:
    """Links that change one setting of the view and keep the others."""
    current = getattr(view, field)
    links = "".join(
        f'<a href="{view.link(**{field: value})}"'
        f"{' aria-current=true' if value == current else ''}>{e(name)}</a>"
        for value, name in choices
    )
    return f'<div class=switch role=group data-field="{e(field)}" aria-label="{e(label)}">{links}</div>'


def _legend(series: Mapping[str, Sequence[int]], colors: Mapping[str, str]) -> str:
    keys = "".join(
        f'<li><i class=key style="--c:{colors.get(name, FALLBACK)}"></i>{e(name)}</li>'
        for name in series
    )
    return f'<ul class="legend">{keys}</ul>'


def _series_table(
    axis: Sequence[date], series: Mapping[str, Sequence[int]], period: str, fmt: str
) -> str:
    head = "".join(f"<th class=n>{e(name)}</th>" for name in series)
    rows = "".join(
        f"<tr><td>{day:{fmt}}</td>"
        + "".join(f"<td class=n>{values[index]}</td>" for values in series.values())
        + f"<td class=n>{sum(values[index] for values in series.values())}</td></tr>"
        for index, day in reversed(list(enumerate(axis)))
    )
    return (
        "<details><summary>Show as table</summary><div class=scroll><table>"
        f"<tr><th>{e(period)}</th>{head}<th class=n>Total</th></tr>{rows}</table></div></details>"
    )


def _count(value: int) -> str:
    """A readout's number, which counts up from zero while the deck boots."""
    return f"<b data-count={value}>{value}</b>"


def _readout_row(cells: Iterable[tuple[str, str, str]]) -> str:
    """The deck's top row: one tile per label, value and note."""
    return (
        '<section class=readouts aria-label="Readouts">'
        + "".join(
            f"<div class=readout style=--i:{index}><span>{e(label)}</span>{value}{note}</div>"
            for index, (label, value, note) in enumerate(cells)
        )
        + "</section>"
    )


def _panel(title: str, sub: str, content: str, label: str, tools: str = "") -> str:
    """A full-width deck panel; ``title``, ``sub`` and ``tools`` are markup, ``label`` is text."""
    return (
        f'<section class="panel wide" aria-label="{e(label)}"><header><h2>{title}</h2>{tools}'
        f"</header><p class=sub>{sub}</p>{content}</section>"
    )


def _readouts(history: list[RunRecord], now: datetime) -> str:
    numbers = kpis(history, now)
    average = sum(numbers.last_30_days) / 30
    median = span(numbers.median_resolve) if numbers.median_resolve is not None else "-"
    since = f"since {history[0].started:%b %d, %Y}" if history else "no run finished yet"
    share = (
        f"<b data-count={round(numbers.merge_share * 100)} data-suffix=%>{numbers.merge_share:.0%}</b>"
        if numbers.merge_share is not None
        else "<b>-</b>"
    )
    cells = (
        ("Merged today", _count(numbers.today), f"<small>{average:.1f} a day over 30 days</small>"),
        ("Last 7 days", _count(numbers.week), sparkline(numbers.last_30_days)),
        ("All time", _count(numbers.total), f"<small>{since}</small>"),
        ("Median time to merge", f"<b>{e(median)}</b>", "<small>first run to merge</small>"),
        (
            "Merge rate",
            f"<div class=gauged>{ring_gauge(numbers.merge_share)}{share}</div>",
            "<small>merged among merged and failed</small>",
        ),
    )
    return _readout_row(cells)


def _issues_of(record: RunRecord) -> str:
    """ "#41, #42": every issue the run worked."""
    return ", ".join(f"#{number}" for number in record.issues or (record.issue,))


def _flight_log(
    snapshot: Snapshot, history: list[RunRecord], palette: Palette, view: CockpitView = DEFAULT_VIEW
) -> str:
    """Retained work over the chosen window, with an empty lane kept for every worker."""
    end = snapshot.now
    choices = (
        ("compressed", "Compressed"),
        ("day", "24 hours"),
        ("week", "7 days"),
        ("month", "30 days"),
        ("all", "All history"),
    )
    compressed = view.flight == "compressed"
    if view.flight in ("all", "compressed"):
        starts = [r.started for r in history] + [w.since for w in snapshot.workers if w.since]
        start = min(starts, default=end - timedelta(days=1))
        start = min(start, end - timedelta(hours=1))
        label = "all retained history"
    else:
        days = {"day": 1, "week": 7, "month": 30}[view.flight]
        start = end - timedelta(days=days)
        label = "the last 24 hours" if days == 1 else f"the last {days} days"
    spans = [
        Span(
            record.worker,
            record.started,
            record.finished,
            palette.models.get(record.model, GREY),
            f"{record.repository}{_issues_of(record)}: {record.kind} run, {record.verdict}, "
            f"{', '.join(record.models_used)}, {span(record.finished - record.started)}",
        )
        for record in once_per_run(history)
        if record.finished >= start
    ]
    for worker in snapshot.workers:
        if (
            worker.state == "working"
            and worker.active
            and worker.since
            and worker.issue is not None
        ):
            spans.append(
                Span(
                    worker.name,
                    worker.since,
                    end,
                    palette.lane(worker.model, worker.agent_kind),
                    f"{worker.repository}#{worker.issue}: running, {worker.step}, {worker.model}, "
                    f"{span(end - worker.since)} so far",
                    live=True,
                )
            )
    lanes = [w.name for w in snapshot.workers]
    lanes += sorted({s.lane for s in spans} - set(lanes))
    scale = (
        " Latest 12 hours take half the chart; each older 12-hour band takes half as much space."
        " Small marks group runs; hover or focus for details. Mixed-model groups are grey."
        if compressed
        else ""
    )
    rows = "".join(
        f"<tr><td>{e(s.lane)}</td><td>{e(s.tip)}</td>"
        f"<td>{s.start.astimezone(UTC):%Y-%m-%d %H:%M:%S UTC}</td>"
        f"<td>{s.end.astimezone(UTC):%Y-%m-%d %H:%M:%S UTC}</td></tr>"
        for s in sorted(spans, key=lambda s: s.start, reverse=True)
    )
    return (
        '<section class="panel wide" id="flight" aria-label="Flight log">'
        f"<header><h2>Flight log</h2>{_switch('Window', view, 'flight', choices)}</header>"
        f"<p class=sub>{len(spans)} work runs from {label}, per worker, coloured by model; "
        f"{sum(1 for s in spans if s.live)} still running.{scale}</p>"
        f"{timeline(spans, lanes, start, end, compressed=compressed)}"
        '<details id="flight-runs"><summary>Show as table</summary><div class=scroll><table>'
        "<tr><th>Worker</th><th>Work run</th><th>Started</th><th>Finished / now</th></tr>"
        f"{rows}</table></div></details></section>"
    )


def _share(history: list[RunRecord], palette: Palette) -> str:
    rows = model_ledger(history)
    legend = "".join(
        f'<li><i class=key style="--c:{palette.models.get(row.model, GREY)}"></i>'
        f"{e(row.model)}<b>{row.runs}</b></li>"
        for row in rows
    )
    return (
        '<section class=panel id="share" aria-label="Model share">'
        "<header><h2>Model share</h2></header>"
        "<p class=sub>Runs in which each model did work.</p>"
        f"<div class=share>"
        f"{donut([(row.model, row.runs) for row in rows], palette.models, 'runs')}"
        f'<ul class="legend tall">{legend}</ul></div></section>'
    )


def _total(history: list[RunRecord], now: datetime, view: CockpitView, palette: Palette) -> str:
    lines = cumulative_by(history, "model")
    start = min((r.started for r in history), default=now - timedelta(days=1))
    merged = sum(len(points) for _, points in lines)
    stacked = view.total == "stacked"
    keep = "".join(
        f"<input type=hidden name={name} value={value}>"
        for name, value in (("by", view.by), ("days", view.days), ("time", view.time))
    )
    if view.flight != "compressed":
        keep += f"<input type=hidden name=flight value={view.flight}>"
    toggle = (
        f'<form class=toggle method=get action="/workers">{keep}<label>'
        f"<input type=checkbox name=total value=stacked{' checked' if stacked else ''}> "
        "Stacked total</label><noscript><button>Show</button></noscript></form>"
    )
    chart = stacked_areas if stacked else cumulative_lines
    shape = "the models stacked into the total" if stacked else "one line per model"
    return (
        '<section class=panel id="total" aria-label="Merged over time">'
        f"<header><h2>Merged over time</h2>{toggle}</header>"
        f"<p class=sub>The running total since the first run, {shape}: {merged} issues.</p>"
        f"{_legend({name: [len(points)] for name, points in lines}, palette.models)}"
        f"{chart(lines, start, now, 'merged', palette.models)}</section>"
    )


def _heat(history: list[RunRecord]) -> str:
    return (
        '<section class=panel id="heat" aria-label="When work gets done">'
        "<header><h2>When work gets done</h2></header>"
        "<p class=sub>Finished runs per weekday and hour (UTC); brighter is busier.</p>"
        f"{heatmap(activity(history), ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'))}</section>"
    )


def _crew(snapshot: Snapshot, palette: Palette) -> str:
    working = sum(1 for worker in snapshot.workers if worker.state == "working")
    issues = {(issue.repository, issue.number): issue for issue in snapshot.issues}
    legend = "".join(
        f'<li><i class=key style="--c:{color}"></i>{e(name)}</li>'
        for name, color in palette.entities.items()
    )
    groups: dict[str, list[WorkerView]] = {}
    for worker in snapshot.workers:
        groups.setdefault(worker.worker, []).append(worker)
    rows = (
        "".join(
            _agent_row(instances, snapshot.now, issues, palette) for instances in groups.values()
        )
        if groups
        else '<p class=empty>No workers yet. <a href="/workers/new">Add one</a> from the agents '
        "installed on this machine.</p>"
    )
    remote = [claim for claim in snapshot.claims if not claim.mine]
    return (
        '<section class="panel wide" aria-label="Crew"><header><h2>Crew</h2>'
        '<a href="/workers/new">Add a worker</a></header>'
        + (
            f'<p class=needs-you><span class="flag blocked">Needs you</span> {blocked} '
            f"{'run waits' if blocked == 1 else 'runs wait'} on something only you can do; "
            "see the blocked rows below.</p>"
            if (blocked := sum(1 for w in snapshot.workers if w.blocker))
            else ""
        )
        + f"<p class=sub>{working} of {len(snapshot.workers)} instances on an issue here. A worker "
        "runs as many issues at once as its account allows; a square is one issue, coloured by "
        "its repository.</p>"
        f'<ul class="legend">{legend}</ul>{rows}'
        + (_remote_row(remote, snapshot.now, issues, palette) if remote else "")
        + "</section>"
    )


def _usage(snapshot: Snapshot) -> str:
    """Each account: limited or available, when its limit resets, which issues wait on it (F13.7)."""
    rows = []
    for account in snapshot.accounts:
        until = account.limited_until
        limited = until is not None and until > snapshot.now
        state = (
            '<span class="flag limited">Usage limit</span>'
            if limited
            else '<span class="flag idle">available</span>'
        )
        reset = (
            when_live(until, snapshot.now) if limited and until else "<span class=quiet>-</span>"
        )
        waiting = ", ".join(
            _out(f"https://github.com/{repository}/issues/{issue}", e(f"{repository}#{issue}"))
            for repository, issue in account.waiting
        )
        rows.append(
            f'<tr data-account="{e(account.name)}"><td class=nowrap>{e(account.name)}</td>'
            f"<td>{state}</td><td class=nowrap>{reset}</td>"
            f"<td>{e(account.pace.text) if account.pace else '<span class=quiet>-</span>'}</td>"
            f"<td>{waiting or '<span class=quiet>-</span>'}</td></tr>"
        )
    count = sum(1 for account in snapshot.accounts if account.state == "limited")
    content = (
        "<div class=scroll><table><thead><tr><th>Account</th><th>State</th><th>Resets</th>"
        f"<th>Weekly quota</th><th>Waiting</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
        if rows
        else '<p class=empty>No accounts yet. Add one under <a href="/settings">Settings</a>.</p>'
    )
    return (
        '<section class="panel wide" id="accounts" aria-label="Accounts"><header><h2>Accounts</h2>'
        f"</header><p class=sub>{count} of {len(snapshot.accounts)} limited. A limited account "
        "takes no new issue until its reset; the issues its workers paused wait on it.</p>"
        f"{content}</section>"
    )


def _throughput(
    history: list[RunRecord], now: datetime, view: CockpitView, palette: Palette
) -> str:
    axis, series = daily_merged(history, now, days=view.days, by=view.by)
    switches = _switch("Split by", view, "by", SPLITS) + _switch(
        "Window", view, "days", ((days, f"{days} days") for days in WINDOWS)
    )
    total = sum(sum(values) for values in series.values())
    return (
        '<section class="panel wide" id="throughput" aria-label="Issues merged per day">'
        f"<header><h2>Issues merged per day</h2><div class=switches>{switches}</div></header>"
        f"<p class=sub>{total} merged in the last {view.days} days, "
        f"{total / view.days:.1f} a day, by {view.by}.</p>"
        f"{_legend(series, palette.entities)}"
        f"{stacked_columns(axis, series, palette.entities, unit='merged')}"
        f"{_series_table(axis, series, 'Day', '%Y-%m-%d')}</section>"
    )


def _mix(history: list[RunRecord], now: datetime, palette: Palette) -> str:
    axis, series = weekly_mix(history, now, weeks=26)
    return (
        '<section class="panel wide" id="mix" aria-label="Model mix per week">'
        "<header><h2>Model mix per week</h2></header>"
        "<p class=sub>Work runs per model per week over half a year. A run using several "
        "models counts once for each.</p>"
        f"{_legend(series, palette.models)}"
        f"{stacked_columns(axis, series, palette.models, unit='runs', width=960, height=240, prefix='week of ')}"
        f"{_series_table(axis, series, 'Week of', '%Y-%m-%d')}</section>"
    )


def _time(history: list[RunRecord], view: CockpitView, palette: Palette) -> str:
    rows = resolve_times(history, by=view.time)
    bars = horizontal_bars(
        [
            (row.name, row.average.total_seconds(), f"{span(row.average)} avg, {row.count} issues")
            for row in rows
        ],
        width=600,
        colors=palette.entities,
    )
    table = "".join(
        f"<tr><td>{e(row.name)}</td><td class=n>{row.count}</td>"
        f"<td class=n>{span(row.average)}</td><td class=n>{span(row.median)}</td></tr>"
        for row in rows
    )
    return (
        '<section class=panel id="time" aria-label="Time to merge">'
        "<header><h2>Time to merge</h2>"
        f"{_switch('Split by', view, 'time', SPLITS)}</header>"
        f"<p class=sub>Average from an issue's first run to its merge, by {view.time}; "
        "slowest first.</p>"
        f"{bars}<details><summary>Show as table</summary><div class=scroll><table>"
        f"<tr><th>{e(view.time.capitalize())}</th><th class=n>Issues</th><th class=n>Average</th>"
        f"<th class=n>Median</th></tr>{table}</table></div></details></section>"
    )


def _ledger(history: list[RunRecord], palette: Palette) -> str:
    rows = model_ledger(history)
    if not rows:
        return ""
    body = "".join(
        f'<tr><td><i class=key style="--c:{palette.models.get(row.model, GREY)}"></i>{e(row.model)}</td>'
        f"<td>{e(row.agent)}</td><td class=n>{row.runs}</td><td class=n>{row.merged}</td>"
        f"<td class=n>{row.merge_share:.0%}</td>"
        f"<td class=n>{span(row.median_resolve) if row.median_resolve else '-'}</td>"
        f"<td class=n>{span(row.work_time)}</td>"
        f"<td class=n>{'-' if row.cost_usd is None else f'${row.cost_usd:.2f}'}</td>"
        f"<td class=n>{row.first_used:%Y-%m-%d}</td><td class=n>{row.last_used:%Y-%m-%d}</td></tr>"
        for row in rows
    )
    return (
        '<section class="panel wide" id="ledger" aria-label="Model ledger">'
        "<header><h2>Model ledger</h2></header>"
        "<p class=sub>Every model this manager has run, most runs first. Work time and cost belong to "
        "a run's final model; a cost is known only where the agent reports one.</p>"
        "<div class=scroll><table><tr><th>Model</th><th>Agent</th><th class=n>Runs</th>"
        "<th class=n>Merged</th><th class=n>Merge share</th><th class=n>Median to merge</th>"
        "<th class=n>Work time</th><th class=n>Cost</th>"
        f"<th class=n>First used</th><th class=n>Last used</th></tr>{body}</table></div></section>"
    )


def _low_disk(snapshot: Snapshot) -> str:
    """Inside the live part of a page, so it comes and goes with the shortage (F10.13)."""
    if not snapshot.low_disk:
        return ""
    return (
        "<p class=paused-all role=status><strong>Low disk space.</strong> Nothing new starts until "
        f"there is room again: {e(snapshot.low_disk)}.</p>"
    )


def cockpit_fragment(
    snapshot: Snapshot,
    history: list[RunRecord],
    view: CockpitView = DEFAULT_VIEW,
    model_colors: ModelColorsSettings | None = None,
) -> str:
    settings = model_colors or ModelColorsSettings()
    history = [record for record in history if record.is_work]
    models = _palette(history, "model", settings)
    return (
        _clock(snapshot.now)
        + _low_disk(snapshot)
        + "<p class=status><i class=dot aria-hidden=true></i>Live: updated "
        + ticking(snapshot.now, snapshot.now)
        + " ago, manager clock <time data-clock>"
        + f"{snapshot.now:%H:%M:%S}</time> UTC</p>"
        + _readouts(history, snapshot.now)
        + "<div class=deck-grid>"
        + _crew(snapshot, _crew_palette(snapshot, models.models, settings))
        + _usage(snapshot)
        + _flight_log(snapshot, history, models, view)
        + _throughput(history, snapshot.now, view, _palette(history, view.by, settings))
        + _share(history, models)
        + _total(history, snapshot.now, view, models)
        + _time(history, view, _palette(history, view.time, settings))
        + _heat(history)
        + _mix(history, snapshot.now, models)
        + _ledger(history, models)
        + "</div>"
    )


DRAIN = (
    '<details class=drain><summary>Finish and exit</summary><form method=post action="/drain">'
    "<p class=quiet>For a restart or an update: starts nothing new, finishes the running work and "
    "ends this manager. This page is gone with it.</p>"
    "<button class=danger>Finish the running work and exit</button></form></details>"
)
"""Outside the live part of the page, so a refresh does not close it (F10.11)."""


def draining_page(snapshot: Snapshot) -> str:
    """The answer to a drain, complete in itself: the manager may be gone right after it."""
    running = "".join(
        f'<li>{e(worker.name)}: <a href="{e(issue_href(worker.repository, worker.issue))}">'
        f"{e(worker.repository)}#{worker.issue}</a></li>"
        for worker in snapshot.workers
        if worker.since and worker.repository and worker.issue  # busy, whatever else it is
    )
    body = "<h1>Finishing</h1>" + (
        f"<p>Still running:</p><ul>{running}</ul>"
        '<p><a href="/workers">Back to the cockpit</a>, which answers until they are done.</p>'
        if running
        else "<p>Nothing is running, so the manager exits now and its pages stop answering.</p>"
    )
    return page(
        "Finishing",
        "/workers",
        snapshot.manager_id,
        body,
        paused=snapshot.paused,
        draining=True,
    )


def cockpit_page(
    snapshot: Snapshot,
    history: list[RunRecord],
    view: CockpitView = DEFAULT_VIEW,
    notice: str = "",
    model_colors: ModelColorsSettings | None = None,
) -> str:
    body = (
        "<h1>Cockpit</h1>"
        "<p class=lede>The crew at work right now, and everything this manager has finished: "
        "kept across restarts in its state directory.</p>"
        f"{_notice(notice)}{'' if snapshot.draining else DRAIN}"
        f"<div id=live>{cockpit_fragment(snapshot, history, view, model_colors)}</div>"
    )
    return page(
        "Cockpit",
        "/workers",
        snapshot.manager_id,
        body,
        live=True,
        paused=snapshot.paused,
        draining=snapshot.draining,
    )


# --- repositories --------------------------------------------------------------------------------


OWNER_FIELDS = [
    *(f for f in fields_of(OwnerSettings) if f.path == "except"),
    *REPOSITORY_FIELDS,
]


def repositories_page(
    snapshot: Snapshot, config: Configuration, notice: str = "", problems: Iterable[str] = ()
) -> str:
    watched = snapshot.repositories
    readouts = _readout_row(
        (
            ("Watched", _count(len(watched)), "<small>repositories you can push to</small>"),
            (
                "Polled",
                _count(sum(1 for repository in watched if repository.watching_since)),
                "<small>at least once</small>",
            ),
            (
                "Issues in progress",
                _count(sum(sum(repository.counts.values()) for repository in watched)),
                "<small>across the watch list</small>",
            ),
            (
                "Claimed here",
                _count(sum(1 for claim in snapshot.claims if claim.mine)),
                "<small>by workers of this machine</small>",
            ),
        )
    )
    add = _panel(
        "Watch a repository",
        "New issues and comments in it are worked from then on.",
        '<form class=inline method=post action="/repositories/add">'
        "<label for=repository>Repository</label>"
        "<div class=combo>"
        '<input id=repository name="repository" placeholder="owner/name or URL" size=36 required '
        "autocomplete=off role=combobox aria-autocomplete=list aria-expanded=false "
        "aria-controls=repository-list>"
        '<ul id=repository-list role=listbox aria-label="Suggestions" hidden></ul></div>'
        f"<button class=primary>Watch repository</button></form>{SUGGEST}",
        "Watch a repository",
    )
    add_owner = _panel(
        "Watch all repositories of an owner",
        "Those you can push to, new ones too, without archived ones.",
        '<form class=inline method=post action="/repositories/owner/add">'
        "<label for=owner>Owner</label>"
        '<input id=owner name="owner" placeholder="user or organisation" size=24 required '
        "autocomplete=off><button class=primary>Watch owner</button></form>",
        "Watch all repositories of an owner",
    )
    owners = "".join(_owner_panel(entry, config, watched) for entry in config.owners)
    panels = []
    for repository in watched:
        counts = ", ".join(f"{count} {name}" for name, count in sorted(repository.counts.items()))
        since = repository.watching_since
        own = next((r for r in config.named if r.repository == repository.name), None)
        inherited = settings_for(
            config.model_copy(update={"repositories": config.owners}), repository.name
        )
        stop = (
            '<form method=post action="/repositories/remove">'
            f'<input type=hidden name="repository" value="{e(repository.name)}">'
            "<button class=danger>Stop watching</button></form>"
        )
        panels.append(
            _panel(
                _out(f"https://github.com/{repository.name}", e(repository.name)),
                f"{'Watching since ' + e(when(since, snapshot.now)) if since else 'Not polled yet'}"
                f"; {e(counts) or 'no active issues'}.",
                _override_form(
                    own or RepositorySettings(repository=repository.name),
                    config.defaults,
                    [w.name for w in config.workers],
                    inherited if is_covered(config, repository.name) else None,
                ),
                repository.name,
                stop,
            )
        )
    listed = "".join(panels) or _panel(
        "Watched",
        "Nothing yet.",
        "<p class=empty>No repository is watched yet. Add one you can push to.</p>",
        "Watched",
    )
    body = (
        "<h1>Repositories</h1>"
        "<p class=lede>New issues and comments in these repositories are worked. A repository "
        "is only added when your account can push to it.</p>"
        f"{_notice(notice)}{_problems(problems)}{readouts}<div class=deck-grid>"
        f"{add}{add_owner}{owners}{listed}</div>"
    )
    return page(
        "Repositories",
        "/repositories",
        snapshot.manager_id,
        body,
        paused=snapshot.paused,
        draining=snapshot.draining,
    )


def _override_inputs(
    fields: Sequence[FormField],
    entry: RepositoryOverrides,
    defaults: DefaultsSettings,
    inherited: RepositoryOverrides | None = None,
) -> str:
    """The fields of an entry; an empty one shows what applies instead."""

    def fallback(path: str) -> str:
        if path == "except":
            return ""
        return display(value_at(inherited, path) if inherited else None) or display(
            value_at(defaults, path)
        )

    return "".join(
        _input(field, display(value_at(entry, field.path)), placeholder=fallback(field.path))
        for field in fields
    )


def _area_rows(repository: RepositorySettings, workers: Iterable[str]) -> str:
    """One group of fields per area and an empty one for the next (F3.12)."""
    groups = []
    for index, area in enumerate([*repository.areas, BLANK_AREA]):
        inputs = "".join(
            _input(
                replace(
                    field,
                    path=area_name(index, field.path),
                    kind="choice" if field.path == "worker" else field.kind,
                    choices=tuple(workers) if field.path == "worker" else field.choices,
                ),
                display(value_at(area, field.path)),
                placeholder="none" if field.path == "worker" else "",
                help_text=HELP[f"areas.{field.path}"],
            )
            for field in AREA_FIELDS
        )
        if area.label:
            name = area_name(index, "remove")
            inputs += f'<p><label><input type=checkbox name="{name}" value=true> Remove</label></p>'
        title = f"Area {area.label}" if area.label else "New area"
        groups.append(f"<fieldset><legend>{e(title)}</legend>{inputs}</fieldset>")
    return "".join(groups)


def _owner_panel(
    entry: OwnerSettings, config: Configuration, watched: Iterable[RepositoryView]
) -> str:
    only = config.model_copy(update={"repositories": [entry]})
    count = sum(1 for repository in watched if is_covered(only, repository.name))
    left_out = f", {len(entry.except_)} left out" if entry.except_ else ""
    inputs = _override_inputs(OWNER_FIELDS, entry, config.defaults)
    return _panel(
        f"All repositories of {_out(f'https://github.com/{entry.owner}', e(entry.owner))}",
        f"{count} watched{left_out}. New ones are found within 10 minutes.",
        "<details><summary>Settings for all of them</summary>"
        '<form method=post action="/repositories/owner/save">'
        f'<input type=hidden name="owner" value="{e(entry.owner)}">'
        "<p class=quiet>Empty fields use the defaults from Settings. A repository's own "
        f"overrides go first.</p>{inputs}"
        "<button class=primary>Save owner</button></form></details>",
        f"All repositories of {entry.owner}",
        '<form method=post action="/repositories/owner/remove">'
        f'<input type=hidden name="owner" value="{e(entry.owner)}">'
        "<button class=danger>Stop watching all</button></form>",
    )


def _override_form(
    repository: RepositorySettings,
    defaults: DefaultsSettings,
    workers: Iterable[str],
    inherited: RepositorySettings | None = None,
) -> str:
    inputs = _override_inputs(REPOSITORY_FIELDS, repository, defaults, inherited)
    source = "its owner's settings, then the defaults" if inherited else "the defaults"
    return (
        f'<details><summary>Overrides</summary><form method=post action="/repositories/save">'
        f'<input type=hidden name="repository" value="{e(repository.repository)}">'
        f"<p class=quiet>Empty fields use {source} from Settings.</p>{inputs}"
        f"{_area_rows(repository, workers)}"
        "<button class=primary>Save overrides</button></form></details>"
    )


# --- fleet ---------------------------------------------------------------------------------------


def _claim_row(claim: ClaimView, now: datetime) -> str:
    state = (
        f'<span title="{e(when(claim.paused_until, now))}">paused, resumes in {ticking(claim.paused_until, now)}</span>'
        if claim.paused_until
        else e(claim.state)
    )
    manager, _, worker = claim.holder.rpartition("/")
    holder = (
        f"<span class=holder>{e(worker)}<span class=quiet>"
        f"{'this manager' if claim.mine else e(manager)}</span></span>"
    )
    reference = f"{claim.repository}#{claim.issue}"
    release = (
        f'<details><summary>Release</summary><form method=post action="/claims/release">'
        f'<input type=hidden name="repository" value="{e(claim.repository)}">'
        f'<input type=hidden name="issue" value="{claim.issue}">'
        + (
            ""
            if claim.mine
            else f"<label>Type <code>{e(reference)}</code> to release another manager's claim "
            f'<input name="confirm" required></label>'
        )
        + "<button class=danger>Release</button></form></details>"
    )
    issue = (
        _out(f"https://github.com/{claim.repository}/issues/{claim.issue}", f"#{claim.issue}")
        + f"<br><small>{_page_link(claim.repository, claim.issue)}</small>"
    )
    return (
        f"<tr><td>{issue}</td><td>{holder}</td><td>{state}</td>"
        f'<td>{e(claim.step)}</td><td class=nowrap title="{claim.renewed:%Y-%m-%d %H:%M} UTC">'
        f"{ticking(claim.renewed, now)} ago</td>"
        f'<td class=nowrap title="{claim.expires:%Y-%m-%d %H:%M} UTC">in {ticking(claim.expires, now)}</td>'
        f"<td class=mono>{e(claim.branch)}</td>"
        f"<td>{release}</td></tr>"
    )


def fleet_fragment(snapshot: Snapshot) -> str:
    claims = snapshot.claims
    repositories = sorted({claim.repository for claim in claims})
    others = {claim.holder.rpartition("/")[0] for claim in claims if not claim.mine}
    readouts = _readout_row(
        (
            ("Claims", _count(len(claims)), f"<small>in {len(repositories)} repositories</small>"),
            (
                "Held here",
                _count(sum(1 for claim in claims if claim.mine)),
                "<small>by workers of this machine</small>",
            ),
            ("Other managers", _count(len(others)), "<small>holding the rest</small>"),
            (
                "Paused",
                _count(sum(1 for claim in claims if claim.paused_until)),
                "<small>until a usage limit resets</small>",
            ),
        )
    )
    parts = []
    for repository in repositories:
        held = sorted((c for c in claims if c.repository == repository), key=lambda c: c.issue)
        rows = "".join(_claim_row(claim, snapshot.now) for claim in held)
        mine = sum(1 for claim in held if claim.mine)
        parts.append(
            _panel(
                e(repository),
                f"{len(held)} claimed, {mine} of them by this manager.",
                "<div class=scroll><table><thead><tr><th>Issue</th><th>Held by</th>"
                "<th>State</th><th>Step</th><th>Renewed</th><th>Expires</th><th>Branch</th>"
                f"<th></th></tr></thead><tbody>{rows}</tbody></table></div>",
                repository,
            )
        )
    listed = "".join(parts) or _panel(
        "Claims",
        "Nothing is held.",
        "<p class=empty>No issue is claimed right now, by this or any other manager.</p>",
        "Claims",
    )
    return _clock(snapshot.now) + f"{readouts}<div class=deck-grid>{listed}</div>"


def fleet_page(snapshot: Snapshot, notice: str = "", problems: Iterable[str] = ()) -> str:
    body = (
        "<h1>Fleet</h1>"
        "<p class=lede>Every issue claimed in the watched repositories, by this manager or any "
        "other. A claim nobody renews for its validity plus grace is free for others.</p>"
        f"{_notice(notice)}{_problems(problems)}<div id=live>{fleet_fragment(snapshot)}</div>"
    )
    return page(
        "Fleet",
        "/fleet",
        snapshot.manager_id,
        body,
        live=True,
        paused=snapshot.paused,
        draining=snapshot.draining,
    )


# --- settings and worker forms -------------------------------------------------------------------


def _attr(model: type[BaseModel], alias: str) -> str:
    return next(
        (name for name, info in model.model_fields.items() if (info.alias or name) == alias), alias
    )


def _saved(saved: str | None, value: str) -> str:
    """The attributes that let the page mark ``value`` while it differs from ``saved``."""
    if saved is None:
        return ""
    changed = value.replace("\r\n", "\n") != saved
    return f' data-saved="{e(saved)}"' + (' class="changed"' if changed else "")


def _ident(field: FormField) -> str:
    return "f-" + field.path.replace(".", "-").replace("[", "-").replace("]", "")


def _input(
    field: FormField,
    value: str,
    placeholder: str = "",
    source: str = "",
    error: bool = False,
    saved: str | None = None,
    help_text: str | None = None,
) -> str:
    name = e(field.path)
    ident = _ident(field)
    # A secret is write-only: its control starts empty, so only what is typed into it counts.
    hint = _saved(saved, "" if field.kind == "secret" else value)
    if field.kind == "bool":
        control = (
            f'<input type=checkbox id="{ident}" name="{name}" value=true'
            f"{' checked' if value == 'true' else ''}{hint}>"
        )
    elif field.kind == "choice":
        options = [("", f"default ({placeholder})")] if field.optional or placeholder else []
        options += [(choice, choice) for choice in field.choices]
        control = (
            f'<select id="{ident}" name="{name}"{hint}>'
            + "".join(
                f'<option value="{e(v)}"{" selected" if v == value else ""}>{e(t)}</option>'
                for v, t in options
            )
            + "</select>"
        )
    elif field.kind == "env":
        control = f'<textarea id="{ident}" name="{name}" rows=3 cols=34 placeholder="NAME=value"{hint}>{e(value)}</textarea>'
    elif field.kind == "lines":
        control = f'<textarea id="{ident}" name="{name}" rows=4 cols=34{hint}>{e(value)}</textarea>'
    elif field.kind == "secret":
        state = "set; leave empty to keep" if value else "not set"
        control = f'<input type=password id="{ident}" name="{name}" placeholder="{state}" autocomplete=off{hint}>'
    else:
        kind = "number" if field.kind == "number" else "text"
        step = " step=any" if field.kind == "number" else ""
        control = (
            f'<input type={kind}{step} id="{ident}" name="{name}" value="{e(value)}" '
            f'placeholder="{e(placeholder)}" size=30{hint}>'
        )
    if help_text is None:
        help_text = HELP.get(field.path, "")
    note = f"<div class=source>{e(source)}</div>" if source else ""
    return (
        f'<div class="field{" error" if error else ""}"><label for="{ident}">{e(field.label)}</label>'
        f"<div>{control}{note}</div><div class=help>{e(help_text)}</div></div>"
    )


def _segment_row(
    maker: str, rows: Sequence[tuple[FormField, str, str, str]], source: str, error: bool
) -> str:
    """One maker's hue segment on one row: its name, then its hue and its width side by side."""
    controls = "".join(
        f'<label for="{_ident(field)}">{e(field.label)}</label>'
        f'<input type=number step=any id="{_ident(field)}" name="{e(field.path)}" '
        f'value="{e(value)}" placeholder="{e(placeholder)}" size=5{_saved(saved, value)}>'
        for field, value, placeholder, saved in rows
    )
    help_text = " ".join(HELP.get(field.path, "") for field, *_ in rows)
    return (
        f'<div class="field segment{" error" if error else ""}" role="group" '
        f'aria-labelledby="segment-{maker}"><span class=maker id="segment-{maker}">'
        f"{e(LABELS[maker])}</span><div><div class=pair>{controls}</div>"
        f"<div class=source>{e(source)}</div></div>"
        f"<div class=help>{e(help_text)}</div></div><!-- segment -->"
    )


SECTIONS = (
    ("manager", "This machine"),
    ("pollInterval", "Polling and trust"),
    ("ui", "This page"),
    ("modelColors", "Model colours"),
    ("fleet", "Fleet"),
    ("defaults", "Defaults for every repository"),
)


def settings_page(
    snapshot_id: str,
    config: Configuration,
    notice: str = "",
    problems: Iterable[str] = (),
    error_paths: frozenset[str] = frozenset(),
    submitted: Mapping[str, str] | None = None,
    paused: bool = False,
    draining: bool = False,
) -> str:
    fields = fields_of(Configuration, skip=frozenset({"workers", "repositories", "accounts"}))
    defaults = Configuration()
    groups: dict[str, list[str]] = {title: [] for _, title in SECTIONS}
    segments: dict[str, list[tuple[FormField, str, str, str]]] = {}
    for field in fields:
        head = field.path.split(".")[0]
        title = next(
            (t for key, t in SECTIONS if key == head),
            "Polling and trust",
        )
        value = (
            submitted.get(field.path, "")
            if submitted is not None
            else display(value_at(config, field.path))
        )
        if field.kind == "bool" and submitted is not None:
            value = "true" if field.path in submitted else "false"
        if field.kind == "secret":
            value = "set" if config.ui.token else ""
        source = "set in the configuration" if is_set(config, field.path) else "default"
        saved = "" if field.kind == "secret" else display(value_at(config, field.path))
        if head == "modelColors":
            maker = field.path.split(".")[1]
            placeholder = display(value_at(defaults, field.path))
            segments.setdefault(maker, []).append((field, value, placeholder, saved))
            if len(segments[maker]) == 2:
                paths = [f.path for f, *_ in segments[maker]]
                error = any(path in error_paths for path in paths)
                configured = any(is_set(config, path) for path in paths)
                origin = "set in the configuration" if configured else "default"
                groups[title].append(_segment_row(maker, segments[maker], origin, error))
            continue
        groups[title].append(
            _input(
                field,
                value,
                display(value_at(defaults, field.path)),
                source,
                field.path in error_paths,
                saved,
            )
        )
    groups["Model colours"].insert(0, hue_wheel(config.model_colors))
    body = "".join(
        f'<fieldset class="panel wide"><legend>{e(title)}</legend>{"".join(inputs)}</fieldset>'
        for title, inputs in groups.items()
        if inputs
    )
    accounts = _accounts(config, submitted)
    page_body = (
        "<h1>Settings</h1>"
        "<p class=lede>Everything here is also in the configuration file; saving writes the file "
        "and applies the change without a restart. Workers and repositories have their own pages. "
        "A value you changed but did not save yet is highlighted."
        f"</p>{_notice(notice)}{_problems(problems)}"
        f'<form class=deck-grid method=post action="/settings" data-unsaved>{body}{accounts}'
        f"<p><button class=primary>Save settings</button></p></form>{UNSAVED}"
    )
    return page("Settings", "/settings", snapshot_id, page_body, paused=paused, draining=draining)


ACCOUNT_FIELDS = fields_of(AccountSettings)
"""The columns of the accounts table: every key of an account (F14.8)."""
_ACCOUNT_COLUMNS = {
    "workers.min": "Fewest workers",
    "workers.max": "Most workers",
    "useUpBefore.from": "Use up from",
    "useUpBefore.to": "Use up to",
}


def _accounts(config: Configuration, submitted: Mapping[str, str] | None = None) -> str:
    rows = []
    for index, name in enumerate([*config.accounts, ""]):
        settings = config.accounts.get(name, AccountSettings())
        cells = []
        for field in ACCOUNT_FIELDS:
            key = f"accounts[{index}].{field.path}"
            saved = display(value_at(settings, field.path))
            value = saved if submitted is None else submitted.get(key, saved)
            kind = "number min=1" if field.kind == "number" else "text"
            hint = ' placeholder="all"' if field.optional else ""
            label = _ACCOUNT_COLUMNS.get(field.path, field.label)
            cells.append(
                f'<td><input type={kind} style="width:7rem;min-width:0" name="{key}" value="{e(value)}"{hint} '
                f'aria-label="{e(label)}"{_saved(saved, value)}></td>'
            )
        rows.append(
            f'<tr><td><input name="accounts[{index}].name" value="{e(name)}" '
            f'placeholder="{"new account" if not name else ""}" aria-label="Account name"{_saved(name, name)}></td>'
            + "".join(cells)
            + (
                f'<td><label><input type=checkbox name="accounts[{index}].remove" value=true{_saved("false", "false")}> remove</label></td>'
                if name
                else "<td></td>"
            )
            + "</tr>"
        )
    return (
        '<fieldset class="panel wide"><legend>Accounts</legend>'
        "<p class=quiet>What workers bill against. Usage limits are tracked per account, so "
        "every worker on one account pauses together. Each worker runs one issue at a time: "
        "add an agent again on the Workers page to run more at once. With a highest "
        "number of workers set, how many run follows the weekly quota, so it is used up between the two "
        "times before its reset.</p>"
        "<div class=scroll><table><thead><tr><th>Name</th>"
        f"{''.join(f'<th>{e(_ACCOUNT_COLUMNS.get(f.path, f.label))}</th>' for f in ACCOUNT_FIELDS)}<th></th></tr>"
        f"</thead><tbody>{''.join(rows)}</tbody></table></div></fieldset>"
    )


WORKER_FIELDS = [f for f in fields_of(WorkerSettings) if not f.path.startswith("installation")]
INSTALLATION_FIELDS = ("type", "path", "env", "root", "profile")


def _installation_text(installation: Mapping[str, Any]) -> str:
    """How a found installation reads: its kind, and where for a portable profile or a path."""
    kind = str(installation.get("type", "path"))
    if kind == "claudecodeportable":
        root = installation.get("root", "~/ClaudeCodePortable")
        return f"ClaudeCodePortable {root}, profile {installation.get('profile', 'default')}"
    if kind == "claudelocal":
        return f"ClaudeLocal {installation.get('root', '~/ClaudeLocal')}"
    if kind == "executable":
        return str(installation.get("path", ""))
    return "on PATH"


def _same_folder(a: str, b: str) -> bool:
    """Whether two folder paths as typed name the same folder, separators and case aside."""

    def norm(path: str) -> str:
        return path.replace("\\", "/").rstrip("/").casefold()

    return norm(a) == norm(b)


def _users(config: Configuration, root: str, profile: str) -> list[str]:
    """The workers that already run this portable profile."""
    return [
        w.name
        for w in config.workers
        if isinstance(w.installation, ClaudeCodePortableInstallation)
        and w.installation.profile == profile
        and _same_folder(w.installation.root, root)
    ]


def _portable_panel(config: Configuration, root: str, profiles: list[dict[str, Any]] | None) -> str:
    """Pick a ClaudeCodePortable folder and see what its profiles offer (F14.4)."""
    picker = (
        '<form method=get action="/workers/new" class=pick>'
        f'<input name="root" value="{e(root)}" data-browse aria-label="ClaudeCodePortable folder" '
        'placeholder="D:\\Agents\\ClaudePortable or ~/ClaudeCodePortable">'
        "<button type=button data-browse-open>Browse…</button>"
        "<button class=primary>Show profiles</button></form>"
        "<div class=browser hidden></div>"
    )
    listed = ""
    if profiles is not None and not profiles:
        listed = f"<p class=quiet>{e(root)} has no ClaudeCodePortable installation: no profiles folder.</p>"
    elif profiles:
        rows = []
        for item in profiles:
            name = str(item["installation"]["profile"])
            users = _users(config, root, name)
            problem = item.get("problem")
            add = (
                '<form method=post action="/workers/add-portable">'
                f'<input type=hidden name="root" value="{e(root)}">'
                f'<input type=hidden name="profile" value="{e(name)}">'
                + (
                    '<button disabled title="Only a profile whose agent answers --version can '
                    'be added">Add</button>'
                    if problem
                    else '<button title="Each click adds one more worker of this profile">'
                    "Add</button>"
                )
                + "</form>"
            )
            rows.append(
                f"<tr><td>{e(name)}</td><td>{e(str(item['agent']))}</td>"
                + (
                    f"<td class=problem>{e(str(problem))}</td>"
                    if problem
                    else f"<td>{e(str(item.get('version', '')))}</td>"
                )
                + f"<td>{e('used by ' + ', '.join(users)) if users else ''}</td>"
                + f"<td>{add}</td></tr>"
            )
        remembered = any(_same_folder(r, root) for r in config.manager.portable_roots)
        remember = (
            ""
            if remembered
            else '<form method=post action="/workers/remember-root">'
            f'<input type=hidden name="root" value="{e(root)}">'
            "<button>Remember this folder</button> <span class=quiet>so agents in it are found "
            "automatically from now on.</span></form>"
        )
        listed = (
            "<div class=scroll><table><thead><tr><th>Profile</th><th>Tool</th><th>Version</th>"
            f"<th>Workers</th><th></th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
            + remember
        )
    return _panel(
        "ClaudeCodePortable folder",
        "Pick the folder of a portable installation to see its profiles, the tool in each and the "
        "version it answers with. Each click on Add adds one more worker of that profile; each "
        "runs one issue at a time.",
        picker + listed + BROWSE_SCRIPT,
        "ClaudeCodePortable folder",
    )


BROWSE_SCRIPT = """<script>
document.querySelectorAll("[data-browse-open]").forEach((open) => open.addEventListener("click", () => {
  const input = open.form.querySelector("[data-browse]");
  const box = open.form.nextElementSibling;
  const button = (text, act) => {
    const b = document.createElement("button");
    b.type = "button"; b.textContent = text; b.addEventListener("click", act); return b;
  };
  const show = (path, drives) => {
    fetch("/browse?" + new URLSearchParams(drives ? {drives: "1"} : {path}))
      .then((answer) => answer.json()).then((list) => {
        box.hidden = false;
        const head = document.createElement("p");
        head.textContent = (list.path || "Drives") + (list.portable ? ": a ClaudeCodePortable folder" : "");
        box.replaceChildren(head);
        if (list.problem) { const p = document.createElement("p"); p.className = "problem"; p.textContent = list.problem; box.append(p); }
        if (list.parent !== null) box.append(button("..", () => list.parent === "" ? show("", true) : show(list.parent, false)));
        list.folders.forEach((folder) => box.append(button(folder.split(/[\\\\/]/).filter(Boolean).pop() || folder, () => show(folder, false))));
        if (list.path) {
          const use = button("Use this folder", () => { input.value = list.path; open.form.submit(); });
          use.className = "primary"; box.append(use);
        }
      });
  };
  show(input.value, false);
}));
</script>"""


def worker_page(
    snapshot_id: str,
    config: Configuration,
    worker: WorkerSettings | None,
    detected: list[dict[str, Any]] | None = None,
    problems: Iterable[str] = (),
    paused: bool = False,
    draining: bool = False,
    root: str = "",
    profiles: list[dict[str, Any]] | None = None,
    notice: str = "",
) -> str:
    title = f"Worker {worker.name}" if worker else "Add a worker"
    current: dict[str, str] = {}
    if worker:
        for field in WORKER_FIELDS:
            current[field.path] = display(getattr(worker, _attr(WorkerSettings, field.path)))
        for key in INSTALLATION_FIELDS:
            current[f"installation.{key}"] = display(getattr(worker.installation, key, None))
    agent = current.get("agent") or _AGENT_KINDS[0]
    local = current.get("installation.type") == "claudelocal"
    inputs = []
    for field in WORKER_FIELDS:
        if field.path == "model":
            inputs.append(_model_input(field, current.get("model", ""), agent))
            continue
        if field.path == "effort":
            inputs.append(_effort_input(field, current.get("effort", ""), agent, local))
            continue
        if field.path == "account":
            options = "".join(
                f"<option{' selected' if name == current.get('account') else ''}>{e(name)}</option>"
                for name in config.accounts
            )
            inputs.append(
                f"<div class=field><label for=f-account>Account</label><div><select id=f-account "
                f'name="account">{options}</select></div><div class=help>Add accounts under Settings.</div></div>'
            )
            continue
        inputs.append(_input(field, current.get(field.path, "")))
    install_type = current.get("installation.type", "path")
    install = [
        _input(
            FormField(
                "installation.type",
                "Installation",
                "choice",
                ("path", "executable", "claudecodeportable", "claudelocal"),
            ),
            install_type,
        ),
        _input(
            FormField("installation.path", "Executable path", "text", optional=True),
            current.get("installation.path", ""),
            "for executable",
        ),
        _input(
            FormField("installation.env", "Environment", "env", optional=True),
            current.get("installation.env", ""),
        ),
        _input(
            FormField("installation.root", "Root folder", "text", optional=True),
            current.get("installation.root", ""),
            "~/ClaudeCodePortable or ~/ClaudeLocal",
        ),
        _input(
            FormField("installation.profile", "Profile", "text", optional=True),
            current.get("installation.profile", ""),
            "for claudecodeportable",
        ),
    ]
    action = f"/workers/{e(worker.name)}" if worker else "/workers/new"
    found = ""
    if detected:
        rows = "".join(
            f"<tr><td>{e(item['name'])}</td><td>{e(item['agent'])}</td>"
            f"<td>{e(_installation_text(item['installation']))}</td>"
            + (
                f"<td class=problem>{e(item['problem'])}</td>"
                if "problem" in item
                else f"<td>{e(item.get('version', ''))}</td>"
            )
            + f'<td><form method=post action="/workers/add-detected"><input type=hidden name="index" value={index}>'
            + (
                '<button disabled title="Only an installation that answers --version can be added">Add</button>'
                if "problem" in item
                else '<button title="Each click adds one more worker, which runs one issue at a time">Add</button>'
            )
            + "</form></td></tr>"
            for index, item in enumerate(detected)
        )
        found = _panel(
            "Found on this machine",
            "Each click on Add adds one more worker of that installation; each runs one issue at a "
            "time. Only an installation that answered with its version can be added. Or describe "
            "one below.",
            "<div class=scroll><table><thead><tr><th>Name</th><th>Agent</th>"
            "<th>Installation</th><th>Version</th><th></th></tr></thead>"
            f"<tbody>{rows}</tbody></table></div>",
            "Found on this machine",
        )
    remove = (
        f'<form method=post action="/workers/{e(worker.name)}/remove"><button class=danger>'
        "Remove worker</button> <span class=quiet>Its issue is released for other workers."
        "</span></form>"
        if worker
        else ""
    )
    portable = "" if worker else _portable_panel(config, root, profiles)
    body = (
        f"<h1>{e(title)}</h1>{_notice(notice)}{_problems(problems)}"
        f'<div class=deck-grid>{portable}{found}<form class=deck-grid method=post action="{action}">'
        f'<fieldset class="panel wide"><legend>Agent</legend>{"".join(inputs)}</fieldset>'
        f'<fieldset class="panel wide"><legend>Installation</legend>{"".join(install)}</fieldset>'
        f"<p><button class=primary>Save worker</button></p></form>{remove}</div>"
        f"{AGENT_OPTIONS_SCRIPT}"
    )
    return page(title, "/", snapshot_id, body, paused=paused, draining=draining)


def _per_agent(table: Callable[[str], tuple[str, ...]]) -> str:
    """Every agent kind's entries of ``table``, as JSON escaped for an attribute."""
    return e(json.dumps({kind: list(table(kind)) for kind in _AGENT_KINDS}))


_AGENT_KINDS = next(f.choices for f in WORKER_FIELDS if f.path == "agent")


def _model_input(field: FormField, value: str, agent: str) -> str:
    """Any model name may be typed; the agent's known ones are offered (F14.21)."""
    suggestions = "".join(f'<option value="{e(name)}">' for name in known_models(agent))
    return (
        f'<div class=field><label for="f-model">{e(field.label)}</label><div>'
        f'<input type=text id="f-model" name="model" value="{e(value)}" '
        f'placeholder="agent default" size=30 list="f-model-list" '
        f'data-models="{_per_agent(known_models)}">'
        f'<datalist id="f-model-list">{suggestions}</datalist></div>'
        "<div class=help>Or any name the agent takes.</div></div>"
    )


def _effort_input(field: FormField, value: str, agent: str, local: bool) -> str:
    """``default`` and exactly the levels the agent accepts; a saved other value stays (F14.21)."""
    levels = () if local else effort_levels(agent)
    choices = ["", *levels, *([value] if value and value not in levels else [])]
    rendered = "".join(
        f'<option value="{e(level)}"{" selected" if level == value else ""}>'
        f"{e(level or 'default (the agent decides)')}</option>"
        for level in choices
    )
    note = "How hard the agent thinks." if levels else "This agent ignores the effort."
    return (
        f'<div class=field><label for="f-effort">{e(field.label)}</label><div>'
        f'<select id="f-effort" name="effort" data-levels="{_per_agent(effort_levels)}"'
        f"{' data-local' if local else ''}>{rendered}</select></div>"
        f'<div class=help id="f-effort-help">{e(note)}</div></div>'
    )


AGENT_OPTIONS_SCRIPT = """<script>
(() => {
  const agent = document.getElementById("f-agent");
  const install = document.getElementById("f-installation-type");
  const effort = document.getElementById("f-effort");
  const model = document.getElementById("f-model");
  if (!agent || !effort || !model) return;
  const levels = JSON.parse(effort.dataset.levels);
  const models = JSON.parse(model.dataset.models);
  const follow = () => {
    const local = install && install.value === "claudelocal";
    const offered = local ? [] : (levels[agent.value] || []);
    const kept = effort.value;
    const choices = ["", ...offered];
    if (kept && !choices.includes(kept)) choices.push(kept);
    effort.replaceChildren(...choices.map((level) => {
      const option = new Option(level || "default (the agent decides)", level);
      option.selected = level === kept;
      return option;
    }));
    document.getElementById("f-effort-help").textContent = offered.length
      ? "How hard the agent thinks." : "This agent ignores the effort.";
    document.getElementById("f-model-list").replaceChildren(
      ...(models[agent.value] || []).map((name) => new Option("", name)));
  };
  agent.addEventListener("change", follow);
  if (install) install.addEventListener("change", follow);
})();
</script>"""


def _notice(text: str) -> str:
    return f"<p class=notice role=status>{e(text)}</p>" if text else ""


def _problems(problems: Iterable[str]) -> str:
    items = list(problems)
    if not items:
        return ""
    lines = "".join(f"<li>{e(problem)}</li>" for problem in items)
    return f"<div class=problems role=alert><strong>Not saved.</strong><ul>{lines}</ul></div>"


# --- issues --------------------------------------------------------------------------------------


def _issue_row(issue: IssueView, workers: Mapping[str, WorkerView], now: datetime) -> str:
    kind = "pull" if issue.pull_request else "issues"
    marked = ' <span class="flag pr" title="A pull request">PR</span>' if issue.pull_request else ""
    link = (
        f"<span class=quiet>{e(issue.repository)}</span><br>"
        + _out(
            f"https://github.com/{issue.repository}/{kind}/{issue.number}",
            f"#{issue.number} {e(issue.title)}",
        )
        + marked
        + f"<br><small>{_page_link(issue.repository, issue.number)}</small>"
    )
    if issue.worker:
        where = "this machine" if issue.local else f"{issue.manager}, remote"
        model = f" on {e(issue.model)}" if issue.model else ""
        who = (
            f"{e(issue.worker)}{model}"
            f'<span class="where{" local" if issue.local else ""}">{e(where)}</span>'
        )
    else:
        who = "<span class=quiet>nobody</span>"
    since = f" for {ticking(issue.since, now)}" if issue.since else ""
    step = f"{e(issue.step)}{since}" if issue.step else ""
    status = e(issue.state)
    if issue.state == "waiting for your answer":
        status = f'<span class="flag feedback">{status}</span>'
    elif issue.state == "paused until the usage limit resets":
        status = f'<span class="flag paused">{status}</span>'
    if issue.wait_reason:
        status += f" <span class=quiet>{e(issue.wait_reason)}</span>"
    if issue.paused_until:
        status += f" <span class=quiet>resets {when(issue.paused_until, now)}</span>"
    if issue.place is not None:
        turn = "next" if issue.place == 1 else f"place {issue.place}"
        status += f"<br><small class=quiet>{turn}: {e(issue.place_reason)}</small>"
    if issue.merge_conflict:
        step += ' <span class="flag conflict">Merge conflict</span>'
    worker = workers.get(issue.worker or "") if issue.local else None
    if worker is not None:
        actions = f"<div class=actions>{_worker_actions(worker)}</div>"
    elif issue.worker:
        actions = '<a href="/fleet">Fleet</a>'
    else:
        actions = ""
    return (
        f"<tr><td>{link}</td><td>{status}</td><td>{who}</td><td class=nowrap>{step}</td>"
        f"<td>{actions}</td></tr>"
    )


def issues_fragment(snapshot: Snapshot) -> str:
    issues = snapshot.issues
    readouts = _readout_row(
        (
            ("Open", _count(len(issues)), "<small>in the watched repositories</small>"),
            (
                "Worked here",
                _count(sum(1 for issue in issues if issue.local)),
                "<small>by workers of this machine</small>",
            ),
            (
                "Worked elsewhere",
                _count(sum(1 for issue in issues if issue.worker and not issue.local)),
                "<small>by other managers</small>",
            ),
            (
                "Waiting",
                _count(sum(1 for issue in issues if not issue.worker)),
                "<small>for a worker, an answer or a review</small>",
            ),
        )
    )
    if not issues:
        listed = (
            "<p class=empty>No open issue in the watched repositories. "
            '<a href="/repositories">Watch another repository</a>.</p>'
        )
    else:
        workers = {worker.name: worker for worker in snapshot.workers}
        order = sorted(
            issues,
            key=lambda i: (
                not i.local,
                i.worker is None,
                i.place is None,
                i.place or 0,
                i.repository,
                i.number,
            ),
        )
        rows = "".join(_issue_row(issue, workers, snapshot.now) for issue in order)
        listed = (
            "<div class=scroll><table><thead><tr><th>Issue</th><th>State</th><th>Worked by</th>"
            f"<th>Step</th><th></th></tr></thead><tbody>{rows}</tbody></table></div>"
        )
    board = _panel(
        "Open issues",
        "Worked on this machine first, then by other managers, then the ones waiting for a "
        "worker in their order, then the rest.",
        listed,
        "Open issues",
    )
    return (
        _clock(snapshot.now) + _low_disk(snapshot) + f"{readouts}<div class=deck-grid>{board}</div>"
    )


def issues_page(snapshot: Snapshot, notice: str = "", problems: Iterable[str] = ()) -> str:
    body = (
        "<h1>Issues</h1>"
        "<p class=lede>Every open issue in the watched repositories, and every pull request a "
        "worker took up, marked PR: what is happening with it and who works it. Workers on this "
        "machine can be paused, stopped or watched.</p>"
        f"{_notice(notice)}{_problems(problems)}<div id=live>{issues_fragment(snapshot)}</div>"
    )
    return page(
        "Issues",
        "/",
        snapshot.manager_id,
        body,
        live=True,
        paused=snapshot.paused,
        draining=snapshot.draining,
    )


# --- the agent's log -----------------------------------------------------------------------------


def _entry(entry: Entry) -> str:
    if entry.kind == "tool":
        return f"<li class=tool><strong>{e(entry.title)}</strong>{e(entry.text)}</li>"
    if entry.kind == "output":
        return f"<li><pre>{e(entry.text)}</pre></li>"
    return f'<li class="{entry.kind}">{e(entry.text)}</li>'


def log_fragment(text: str | None) -> str:
    if text is None:
        content = "<p class=empty>This worker has not run yet, so there is no log.</p>"
    elif not (entries := transcript(text)):
        content = "<p class=empty>The agent has started; its first output appears here.</p>"
    else:
        content = f"<ol class=log>{''.join(_entry(entry) for entry in entries)}</ol>"
    return _panel(
        "Transcript", "Messages, commands and their output, oldest first.", content, "Transcript"
    )


def log_page(snapshot: Snapshot, worker: WorkerView, text: str | None) -> str:
    about = f" on #{worker.issue} {e(worker.issue_title)}" if worker.issue is not None else ""
    body = (
        f"<h1>{e(worker.name)}{about}</h1>"
        f"<p class=lede>What {e(worker.agent)} on {e(worker.model)} says and does, as it "
        "happens: messages, the commands and tools it runs, and their output.</p>"
        f'<div class=actions style="justify-content:flex-start;margin-bottom:1rem">{_worker_actions(worker, with_log=False)}</div>'
        f"<div id=live>{log_fragment(text)}</div>"
    )
    return page(
        f"Log of {worker.name}",
        "/workers",
        snapshot.manager_id,
        body,
        live=True,
        paused=snapshot.paused,
        draining=snapshot.draining,
    )


# --- one issue -----------------------------------------------------------------------------------


def issue_href(repository: str, number: int) -> str:
    """The UI's own page of an issue (F14.6); it opens in the same tab."""
    return f"/issues/{repository}/{number}"


def _page_link(repository: str, number: int) -> str:
    return f'<a href="{e(issue_href(repository, number))}">Issue page</a>'


def _holder(holder: str, mine: bool) -> str:
    manager, _, worker = holder.rpartition("/")
    return (
        f"<span class=holder>{e(worker)}<span class=quiet>"
        f"{'this manager' if mine else e(manager)}</span></span>"
    )


def _fact(label: str, value: str) -> str:
    return f"<dt>{e(label)}</dt><dd>{value}</dd>"


def _claim_panel(detail: IssueDetail, now: datetime) -> str:
    issue, claim = detail.issue, detail.claim
    facts = _fact("Now", e(issue.state))
    if claim is None:
        content = f"<dl class=facts-grid>{facts}</dl><p class=empty>Nobody holds it.</p>"
    else:
        state = e(claim.state)
        if claim.paused_until:
            state += f" <span class=quiet>until {when(claim.paused_until, now)}</span>"
        if claim.wait_reason:
            state += f" <span class=quiet>{e(claim.wait_reason)}</span>"
        if claim.merge_conflict:
            state += ' <span class="flag conflict">Merge conflict</span>'
        model = f" <span class=quiet>on {e(claim.model)}</span>" if claim.model else ""
        facts += (
            _fact("Held by", _holder(claim.holder, claim.mine) + model)
            + _fact("State", state)
            + _fact("Step", e(claim.step))
            + _fact("Branch", f"<span class=mono>{e(claim.branch)}</span>")
            + _fact("Renewed", when_live(claim.renewed, now))
            + _fact("Expires", when_live(claim.expires, now))
        )
        content = f"<dl class=facts-grid>{facts}</dl>"
    return _panel("Claim", "Who works it, at which step, and until when.", content, "Claim")


def _with(run: RunRecord) -> str:
    """The other issues of the bundle the run worked."""
    others = ", ".join(f"#{number}" for number in run.issues if number != run.issue)
    return f" <span class=quiet>with {others}</span>" if others else ""


def _runs_panel(detail: IssueDetail) -> str:
    if not detail.runs:
        content = "<p class=empty>No run has finished on this issue yet.</p>"
    else:
        rows = "".join(
            f"<tr><td class=nowrap>{run.started:%Y-%m-%d %H:%M}</td>"
            f"<td class=nowrap>{span(run.finished - run.started)}</td>"
            f"<td>{_holder(f'{run.manager or "?"}/{run.worker}', False)}</td>"
            f"<td>{e(run.agent)}</td><td>{e(', '.join(run.models_used))}</td><td>{e(run.kind)}{_with(run)}</td>"
            f"<td>{e(run.verdict)}</td></tr>"
            for run in detail.runs
        )
        content = (
            "<div class=scroll><table><thead><tr><th>Started</th><th>Took</th><th>By</th>"
            "<th>Agent</th><th>Model</th><th>Kind</th><th>Verdict</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></div>"
        )
    return _panel(
        "Runs",
        "Every finished run, by any manager, oldest first: from the claim and this manager's "
        "history.",
        content,
        "Runs",
    )


def _journal_panel(detail: IssueDetail) -> str:
    if detail.journal is None:
        content = (
            "<p class=empty>The journal is not available on this machine: no worktree of this "
            "issue here, or no journal in it.</p>"
        )
    else:
        content = f"<pre class=journal>{e(detail.journal)}</pre>"
    return _panel(
        "Journal",
        "<code>.ghiw/journal.md</code> of this machine's worktree: scenarios, decisions, what is "
        "done and what is next.",
        content,
        "Journal",
    )


def _outcome_panel(detail: IssueDetail) -> str:
    outcome = detail.outcome
    if outcome is None:
        content = (
            "<p class=empty>There is no outcome yet on this machine, or it does not follow the "
            "contract.</p>"
        )
    else:
        parts = [f"<p><span class=flag>{e(outcome.kind)}</span> {e(outcome.summary)}</p>"]
        if outcome.scenarios:
            items = "".join(f"<li>{e(scenario)}</li>" for scenario in outcome.scenarios)
            parts.append(f"<h3>Scenarios</h3><ul>{items}</ul>")
        if outcome.questions:
            questions = "".join(
                f"<li>{e(question.text)}<ul>"
                + "".join(f"<li>{e(option)}</li>" for option in question.options)
                + "</ul>"
                + (
                    f"<p><strong>Recommended:</strong> {e(question.recommendation)}</p>"
                    if question.recommendation
                    else ""
                )
                + "</li>"
                for question in outcome.questions
            )
            parts.append(f"<h3>Questions</h3><ol>{questions}</ol>")
        content = "".join(parts)
    return _panel(
        "Outcome",
        "<code>.ghiw/outcome.json</code> of this machine's worktree: how the last run ended.",
        content,
        "Outcome",
    )


def _log_panel(detail: IssueDetail) -> str:
    claim = detail.claim
    if detail.log_worker:
        entries = transcript(detail.log or "")
        listed = (
            f"<ol class=log>{''.join(_entry(entry) for entry in entries)}</ol>"
            if entries
            else "<p class=empty>The agent has started; its first output appears here.</p>"
        )
        content = (
            f'{listed}<p><a href="/workers/{e(detail.log_worker)}/log">The whole log of '
            f"{e(detail.log_worker)}</a></p>"
        )
    elif claim is not None and claim.state in ("working", "paused") and not claim.mine:
        manager = claim.holder.rpartition("/")[0]
        content = (
            f"<p class=empty>{e(claim.holder)} works it, so the log lives on the holder's "
            f"manager, {e(manager)}.</p>"
        )
    else:
        content = "<p class=empty>No agent of this machine is running on this issue.</p>"
    return _panel(
        "Log tail",
        f"The last {LOG_TAIL} lines of the running agent's output, as on the Log page.",
        content,
        "Log tail",
    )


def _history_panel(detail: IssueDetail) -> str:
    if not detail.history:
        content = "<p class=empty>This issue was never claimed, or its claim is gone.</p>"
    else:
        rows = "".join(
            f"<tr><td>{change.at:%Y-%m-%d %H:%M} UTC</td>"
            f"<td>{e(change.what)}"
            + (
                f" <span class=quiet>&times; {change.renewals}</span>"
                if change.renewals > 1
                else ""
            )
            + f"</td><td class=mono>{e(change.holder)}</td><td>{change.generation}</td>"
            f"<td>{e(change.state.value)}</td><td>{e(change.step)}</td></tr>"
            for change in detail.history
        )
        content = (
            "<div class=scroll><table><thead><tr><th>When</th><th>What</th><th>Holder</th>"
            "<th>Generation</th><th>State</th><th>Step</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></div>"
        )
    return _panel(
        "Claim history",
        "Every version of the claim, newest first; consecutive renewals are one row.",
        content,
        "Claim history",
    )


def issue_fragment(detail: IssueDetail, now: datetime) -> str:
    return (
        _clock(now)
        + "<div class=deck-grid>"
        + _claim_panel(detail, now)
        + _runs_panel(detail)
        + _outcome_panel(detail)
        + _journal_panel(detail)
        + _log_panel(detail)
        + _history_panel(detail)
        + "</div>"
    )


def _issue_actions(detail: IssueDetail, pull_request: str | None) -> str:
    issue = detail.issue
    href = e(issue_href(issue.repository, issue.number))
    reference = f"{issue.repository}#{issue.number}"
    actions = []
    if pull_request:
        actions.append(_out(pull_request, "Open PR", " class=button"))
    actions.append(
        f'<form method=post action="{href}/skip"><button title="Label it worker:skip: no worker '
        'takes it, and a run in progress stops at its next checkpoint">Skip</button></form>'
    )
    claim = detail.claim
    if detail.held and claim is not None:
        confirm = (
            ""
            if claim.mine
            else f"<label>Type <code>{e(reference)}</code> to release another manager's claim "
            '<input name="confirm" required></label>'
        )
        actions.append(
            f'<details><summary>Release</summary><form method=post action="{href}/release">'
            f"{confirm}<button class=danger>Release</button></form></details>"
        )
    if detail.log_worker:
        actions.append(f'<a class=button href="/workers/{e(detail.log_worker)}/log">Log</a>')
    return (
        '<div class=actions style="justify-content:flex-start;margin-bottom:1rem">'
        f"{''.join(actions)}</div>"
    )


def issue_page(
    manager_id: str,
    detail: IssueDetail,
    now: datetime,
    pull_request: str | None = None,
    notice: str = "",
    problems: Iterable[str] = (),
    paused: bool = False,
    draining: bool = False,
) -> str:
    issue = detail.issue
    title = _out(
        f"https://github.com/{issue.repository}/issues/{issue.number}",
        f"#{issue.number} {e(issue.title)}",
    )
    body = (
        f"<h1>{title}</h1>"
        f"<p class=lede>{e(issue.repository)}: its runs, the journal and outcome of its "
        "worktree on this machine, the tail of a local agent's log, and the claim's history.</p>"
        f"{_notice(notice)}{_problems(problems)}{_issue_actions(detail, pull_request)}"
        f"<div id=live>{issue_fragment(detail, now)}</div>"
    )
    return page(
        f"#{issue.number} {issue.title}",
        "/",
        manager_id,
        body,
        live=True,
        paused=paused,
        draining=draining,
    )
