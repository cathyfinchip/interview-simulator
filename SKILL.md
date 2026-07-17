---
name: interview-simulator
description: Use when a user wants to rehearse a job interview (面试模拟器). Given a resume + target position (+ optional company / JD / company info), it lists the 5 interview rounds and generates round-appropriate questions GROUNDED IN THE RESUME, and on request a first-person 标答 (model answer) simulated from the candidate's own experience. Fully offline, no API keys.
---

# Interview Simulator (面试模拟器)

A self-contained, zero-dependency (Python standard library only) interview-prep
utility. The user supplies a **resume** and a **target position** (optionally a
**company name**, **JD**, and **company info**), picks an **interview round**,
and gets questions grounded in their own resume. For any question they can ask
for a **标答 (model answer)** — written in the **candidate's first-person voice**
and **simulated from the resume's actual experience**.

## Division of labor (READ THIS FIRST)

`interview_simulator.py` runs **fully offline** and **never touches the
network**. It works only on the inputs it is handed:

- It parses the `resume`, extracts skills + projects, and fills question and
  model-answer templates with those real details.
- If you pass `jd` and/or `company_info`, it also mixes in JD keywords for
  extra grounding.

**The web search is YOUR job, not the runner's.** If the user gives only a
company **name** with no JD / company info:

1. YOU (the calling agent — Claude Code / Codex / Cursor) **search the web
   FIRST** for the company background and the job description for that position.
2. Then pass what you found into the runner as `company_info` and `jd`.
3. `interview_simulator.py` then produces JD-aware, resume-grounded questions.

Running the runner with only a company name is **not** a failure — it simply
produces resume-grounded questions without JD keywords. Do the web search to
make them sharper.

## Fixed flow

1. Call `mode: "plan"` with `resume` + `position` to see the 5 rounds and a
   `resume_summary` (extracted skills + projects). Confirm the round with the user.
2. If only a company name is known, web-search the company + JD and prepare
   `company_info` / `jd`.
3. Call `mode: "round"` with the chosen `round`. Set `show_model_answers: true`
   only when the user asks for 标答.

## The 5 rounds

- `hr` — HR 面：求职动机、文化匹配、职业规划、薪资/到岗。
- `ability_coding` — 能力面·技术/硬技能：编码 / 核心硬技能，结合简历技术栈。
- `ability_project` — 能力面·项目深挖：针对某个具体项目的能力点深挖。
- `business` — 业务面：项目经验 + 业务场景『你会怎么做』。
- `ceo` — CEO 面：视野、担当、判断力、『为什么是你』。

## How to call run.py

Pass a JSON file path, or pipe the JSON object on stdin:

```bash
python3 interview_simulator.py examples/plan.json
```

```bash
echo '{"mode":"round","resume":"...多行简历...","position":"后端开发工程师","round":"ability_project","show_model_answers":true}' | python3 interview_simulator.py
```

### Modes

- `plan` — `{mode, resume, position, company?, jd?}`. Returns `data.position`,
  `data.company`, `data.rounds` (all 5), `data.resume_summary`
  (`skills`, `projects[{name, bullets}]`, optional `years_hint`), and
  `data.guidance`.
- `round` — `{mode, resume, position, company?, jd?, company_info?, round,
  num_questions?=5, show_model_answers?=false}`. Returns `data.round`,
  `data.name_cn`, `data.position`, `data.company`, and `data.questions[]`. Each
  question has `id`, `question`, `competency`, `rationale`, `answer_tips`, and
  (only when `show_model_answers` is true) a `model_answer` plus a top-level
  `data.note` explaining that model answers are simulated from the user's resume.

## Grounding & model answers

- Questions pull the **real project names and skills** parsed from the resume
  (and JD keywords when provided). They are not generic.
- `model_answer` is **first-person** ("在【项目名】中，我负责……，通过……，最终……")
  and is built from the resume's actual bullets. Where the resume lacks a
  detail (e.g. a number), it uses a clearly bracketed placeholder like
  `【补充具体数字】` — it never invents employers, projects, or metrics.

## Success

On success the runner prints one JSON object and exits `0`:

```text
result.ok == true
result.skill == "interview-simulator"
result.mode == <the requested mode>
result.data is present
```

Machine-checkable per mode:

```text
plan:   len(data.rounds) == 5; data.resume_summary.projects/skills are extracted from the resume
round:  data.round is one of the 5; len(data.questions) <= num_questions; model_answer present iff show_model_answers
```

On any error the runner prints `{"ok": false, ..., "error": {"code", "message"}}`
and exits `1`. It never prints a Python traceback. Error codes: `BAD_INPUT`,
`UNKNOWN_MODE`, `INTERNAL`.
