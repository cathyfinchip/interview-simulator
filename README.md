# Interview Simulator Skill (面试模拟器)

A self-contained, offline, **zero-dependency** FinChip Studio Skill for
interview rehearsal. Give it a **resume** + a **target position** (optionally a
**company**, **JD**, and **company info**), pick an **interview round**, and it
returns round-appropriate questions **grounded in the resume** — plus, on
request, a first-person **标答 (model answer)** simulated from the candidate's own
experience.

It has two modes:

1. **plan** — parse the resume, list the 5 interview rounds, and return a
   `resume_summary` (extracted skills + projects) with guidance.
2. **round** — generate questions for one round; each question probes a
   competency and (optionally) carries a first-person model answer.

## Division of labor (offline runner + agent-side web search)

`interview_simulator.py` runs **completely offline**: no network, no API keys,
no filesystem writes. It only uses the inputs you give it (`resume`, `jd`,
`company_info`).

If the user knows only a **company name**, the **calling agent** (Claude Code /
Codex / Cursor) should **search the web first** for the company + JD and pass
them in as `company_info` / `jd`. The runner never performs that search — see
`SKILL.md`.

## Install

No installation and no `pip` are needed — the Skill uses only the Python
standard library (`json`, `argparse`, `sys`, `re`, `hashlib`).

Just confirm you have Python 3.9 or newer:

```bash
python3 --version   # expect Python 3.9+
```

Then clone the repo and run `interview_simulator.py`. On EC2 (Amazon Linux) the
system `python3` is sufficient; there is nothing else to provision.

## Invocation

Pass a JSON file path, or pipe the JSON object on stdin:

```bash
python3 interview_simulator.py examples/plan.json
```

```bash
python3 interview_simulator.py examples/round_hr.json
```

### Input shape

```jsonc
// plan
{"mode": "plan", "resume": "多行简历文本", "position": "后端开发工程师", "company": "示例科技"}

// round  (num_questions defaults to 5, show_model_answers defaults to false)
{
  "mode": "round",
  "resume": "多行简历文本",
  "position": "后端开发工程师",
  "company": "示例科技",
  "jd": "岗位职责……要求熟悉 Java、分布式、Redis……",
  "company_info": "示例科技是一家专注金融风控的公司……",
  "round": "ability_project",
  "num_questions": 5,
  "show_model_answers": true
}
```

`round` must be one of: `hr`, `ability_coding`, `ability_project`, `business`,
`ceo`.

## Success output example

Running `python3 interview_simulator.py examples/plan.json` prints a single JSON
object on stdout and exits `0`:

```json
{
  "ok": true,
  "skill": "interview-simulator",
  "version": "0.1.0",
  "mode": "plan",
  "data": {
    "position": "后端开发工程师",
    "company": "示例科技有限公司",
    "rounds": [
      {"id": "hr", "name_cn": "HR 面", "desc": "..."},
      {"id": "ability_coding", "name_cn": "能力面·技术/硬技能", "desc": "..."},
      {"id": "ability_project", "name_cn": "能力面·项目深挖", "desc": "..."},
      {"id": "business", "name_cn": "业务面", "desc": "..."},
      {"id": "ceo", "name_cn": "CEO 面", "desc": "..."}
    ],
    "resume_summary": {
      "skills": ["Java", "Go", "Python", "Spring Boot", "Redis", "Kafka", "MySQL", "..."],
      "projects": [
        {"name": "实时风控系统", "bullets": ["负责风控规则引擎的设计与实现……", "..."]},
        {"name": "智能对账平台", "bullets": ["独立负责对账核心模块……", "..."]}
      ],
      "years_hint": "约 3 年"
    },
    "guidance": "选择一个 round 运行；若只给了公司名而无 JD/公司介绍，调用方 agent 应先联网搜索公司与岗位 JD 再传入 company_info/jd。"
  }
}
```

For `round`, `data.questions[]` each have `id`, `question`, `competency`,
`rationale`, `answer_tips`, and — only when `show_model_answers` is true — a
first-person `model_answer` plus a top-level `data.note`.

## Grounding & model answers

- Questions embed the **real project names / skills** parsed from the resume
  (and JD keywords when a JD is provided), so they are specific, not generic.
- `model_answer` is written in the **candidate's first-person voice** and is
  derived from the resume's actual bullets. Gaps use clearly bracketed
  placeholders like `【补充具体数字】`; the Skill never invents employers,
  projects, or metrics. Output is deterministic (any variety is seeded by
  `sha256(resume + round)`).

## Error handling

The whole program is wrapped so a Python traceback is never printed. On any
failure the Skill prints a structured envelope and exits `1`:

```json
{
  "ok": false,
  "skill": "interview-simulator",
  "version": "0.1.0",
  "error": {"code": "BAD_INPUT", "message": "'round' must be one of: hr, ability_coding, ability_project, business, ceo."}
}
```

Error codes:

- `BAD_INPUT` — input is not valid JSON, is missing `resume`/`position`, has an
  invalid `round`, or has a malformed `num_questions` / `show_model_answers`.
- `UNKNOWN_MODE` — `mode` is not `plan` or `round`.
- `INTERNAL` — any unexpected failure (still returned as a clean envelope).

Success is `ok:true` + exit `0`; every error is `ok:false` + exit `1`.

## GitHub repo naming suggestion

`finchip-interview-simulator-skill`
