#!/usr/bin/env python3
"""
FinChip Studio Skill: interview-simulator (面试模拟器)

A self-contained, offline, zero-dependency interview-preparation utility.
Accepts a single JSON object on stdin (or as a file argument) and dispatches on
its `mode` field:

- plan:   parse the resume, list the 5 interview rounds, and return a
          resume_summary (extracted skills + projects) plus guidance.
- round:  generate round-appropriate, RESUME-GROUNDED interview questions for
          one of the 5 rounds; optionally attach a first-person 标答
          (model answer) SIMULATED FROM THE CANDIDATE'S OWN RESUME EXPERIENCE.

DIVISION OF LABOR: this runner works fully offline on the PROVIDED inputs
(resume / jd / company_info). It never touches the network and reads no API
keys. If the caller only knows a company NAME, the calling agent should search
the web for the company / JD first and pass it in as `company_info` / `jd`
(see SKILL.md); the web search is the agent's job, not this runner's.

Output envelope (deterministic):
  success -> {"ok": true,  "skill": ..., "version": ..., "mode": ..., "data": {...}}
  error   -> {"ok": false, "skill": ..., "version": ..., "error": {"code", "message"}}
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from typing import Any, Dict, List, Optional

SKILL_NAME = "interview-simulator"
SKILL_VERSION = "0.1.0"

VALID_MODES = ("plan", "round")

# The 5 interview rounds this Skill supports.
ROUNDS: Dict[str, Dict[str, str]] = {
    "hr": {
        "name_cn": "HR 面",
        "desc": "考察求职动机、文化匹配、职业规划以及薪资/到岗等事务性问题。",
    },
    "ability_coding": {
        "name_cn": "能力面·技术/硬技能",
        "desc": "围绕岗位所需的编码 / 核心硬技能，结合你简历中的技术栈提问。",
    },
    "ability_project": {
        "name_cn": "能力面·项目深挖",
        "desc": "针对你简历中某个具体项目的能力点做深入追问。",
    },
    "business": {
        "name_cn": "业务面",
        "desc": "结合项目经历，给出业务场景问『你会怎么做』。",
    },
    "ceo": {
        "name_cn": "CEO 面",
        "desc": "考察视野、担当、判断力以及『为什么是你』。",
    },
}

MODEL_ANSWER_NOTE = (
    "标答（模型答案）是基于你本人简历中的经历模拟生成的第一人称参考答案；"
    "其中【】括起的部分需要你根据真实情况补充。请把它当作组织语言的脚手架，"
    "不要照搬，更不要编造简历里没有的经历、雇主或数字。"
)

PLAN_GUIDANCE = (
    "选择一个 round 运行；若只给了公司名而无 JD/公司介绍，"
    "调用方 agent 应先联网搜索公司与岗位 JD 再传入 company_info/jd。"
)


class SkillError(Exception):
    """Raised for user-facing errors. `code` becomes the error envelope code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# Resume parsing (heuristic, deterministic, offline)
# ---------------------------------------------------------------------------

BULLET_RE = re.compile(r"^\s*(?:[-•·*●▪◦‣▶–]|\d+[.)、])\s+")

# Section-header keywords (a short line equal-to / starting-with one of these
# opens a section). Lowercased for matching.
SECTION_SKILLS = {
    "技能", "专业技能", "个人技能", "技术技能", "技术栈", "专业技术",
    "技能清单", "掌握技能", "核心技能", "skills", "technical skills",
    "tech stack", "core skills", "core competencies",
}
SECTION_PROJECTS = {
    "项目经历", "项目经验", "项目", "主要项目", "项目实践", "核心项目",
    "projects", "project experience", "selected projects",
}
SECTION_OTHER = {
    "工作经历", "工作经验", "实习经历", "职业经历", "教育经历", "教育背景",
    "自我评价", "个人评价", "获奖经历", "荣誉奖项", "个人信息", "基本信息",
    "联系方式", "求职意向", "work experience", "experience", "education",
    "summary", "awards", "profile", "objective",
}

# Descriptor sub-labels that appear UNDER a project header and should be folded
# into that project's bullets rather than starting a new project.
DESCRIPTOR_LABELS = (
    "项目描述", "项目简介", "项目介绍", "项目背景", "职责", "主要职责",
    "我的职责", "个人职责", "角色", "担任角色", "技术栈", "使用技术",
    "project description", "responsibilities", "role", "tech stack",
)
TECH_DESCRIPTORS = ("技术栈", "使用技术", "tech stack")

SKILL_INLINE_LABELS = (
    "技能", "专业技能", "个人技能", "技术技能", "技术栈", "掌握", "熟悉",
    "精通", "了解", "编程语言", "语言", "框架", "工具", "数据库", "skills",
)

SKILL_TOKEN_SPLIT = re.compile(r"[、,，/|;；·•\t]+|(?:\s{2,})|(?:\s+and\s+)")

YEARS_PATTERNS = [
    re.compile(r"(\d+)\s*年(?:以上)?(?:的)?(?:工作|从业|研发|开发)?经[验历]"),
    re.compile(r"(?:工作|从业)经[验历]\s*[:：]?\s*(\d+)\s*年"),
    re.compile(r"(\d+)\s*\+?\s*years?(?:\s+of)?\s+(?:experience|exp)", re.IGNORECASE),
]


def _first_after_colon(line: str) -> str:
    """Return the text after the first ':' or '：', or '' if there is none."""
    for sep in ("：", ":"):
        if sep in line:
            return line.split(sep, 1)[1].strip()
    return ""


def _strip_bullet(raw: str) -> str:
    return BULLET_RE.sub("", raw).strip()


def _classify_section(line: str) -> Optional[str]:
    """Return 'skills' / 'projects' / 'other' if `line` is a section header."""
    stripped = line.strip().strip(":：").strip()
    low = stripped.lower()
    if len(stripped) > 24:  # a real header is short
        return None
    label = low.split("：")[0].split(":")[0].strip()
    if label in SECTION_SKILLS or low in SECTION_SKILLS:
        return "skills"
    if label in SECTION_PROJECTS or low in SECTION_PROJECTS:
        return "projects"
    if label in SECTION_OTHER or low in SECTION_OTHER:
        return "other"
    return None


def _tokenize_skills(content: str) -> List[str]:
    tokens: List[str] = []
    for part in SKILL_TOKEN_SPLIT.split(content):
        if not part:
            continue
        token = part.strip(" \t:：-—。.、").strip()
        # If the fragment still carries a "label：value", keep the value.
        if "：" in token or ":" in token:
            token = _first_after_colon(token) or token.split("：")[-1].split(":")[-1]
            token = token.strip()
        if token and len(token) <= 30:
            tokens.append(token)
    return tokens


def _has_skill_label(line: str) -> bool:
    low = line.lower()
    head = low.split("：")[0].split(":")[0]
    return ("：" in line or ":" in line) and any(lab in head for lab in SKILL_INLINE_LABELS)


def _clean_project_name(text: str) -> str:
    name = text.strip()
    name = re.sub(
        r"^(项目名称|项目名|项目经历|项目|project name|project)\s*[:：]?\s*",
        "",
        name,
        flags=re.IGNORECASE,
    )
    name = re.sub(r"^项目\s*[一二三四五六七八九十\d]+\s*[:：.、)）]?\s*", "", name)
    name = re.sub(r"^[\d]+\s*[.)、]\s*", "", name)
    # Drop a trailing parenthetical that looks like a date range.
    name = re.sub(r"\s*[\(（][^)）]*\d{4}[^)）]*[\)）]\s*$", "", name)
    name = name.strip(" -—:：|")
    return name or "未命名项目"


def _detect_years(resume: str) -> Optional[str]:
    for pattern in YEARS_PATTERNS:
        match = pattern.search(resume)
        if match:
            return f"约 {match.group(1)} 年"
    return None


def _dedupe(items: List[str]) -> List[str]:
    seen = set()
    out = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def parse_resume(resume: str) -> Dict[str, Any]:
    """Heuristically extract skills, projects, and a years hint from a resume."""
    skills: List[str] = []
    projects: List[Dict[str, Any]] = []
    pending_header: Optional[str] = None
    current: Optional[str] = None

    for raw in resume.splitlines():
        line = raw.strip()
        if not line:
            continue

        section = _classify_section(line)
        if section is not None:
            current = section
            if section == "skills":
                inline = _first_after_colon(line)
                if inline:
                    skills.extend(_tokenize_skills(inline))
            pending_header = None
            continue

        is_bullet = bool(BULLET_RE.match(raw))
        text = _strip_bullet(raw)

        if current == "skills":
            content = _first_after_colon(line) or (text if is_bullet else line)
            skills.extend(_tokenize_skills(content))
            continue

        if current == "projects":
            low_head = line.lower().split("：")[0].split(":")[0]
            is_descriptor = any(low_head.startswith(lab) for lab in DESCRIPTOR_LABELS)
            if is_bullet or is_descriptor:
                content = _first_after_colon(line) if is_descriptor else text
                content = content or text
                if projects:
                    projects[-1]["bullets"].append(content)
                else:
                    projects.append({"name": "未命名项目", "bullets": [content]})
                if any(lab in low_head for lab in TECH_DESCRIPTORS):
                    skills.extend(_tokenize_skills(content))
            else:
                projects.append({"name": _clean_project_name(line), "bullets": []})
            continue

        # Outside a recognised section.
        if not is_bullet and _has_skill_label(line):
            skills.extend(_tokenize_skills(_first_after_colon(line)))
            continue
        if is_bullet:
            if pending_header is not None:
                projects.append({"name": _clean_project_name(pending_header), "bullets": [text]})
                pending_header = None
            elif projects:
                projects[-1]["bullets"].append(text)
        else:
            pending_header = line

    skills = _dedupe([s for s in skills if s])
    # Keep only projects that actually carry some grounding (a real name or bullets).
    projects = [p for p in projects if p["bullets"] or p["name"] != "未命名项目"]

    summary: Dict[str, Any] = {"skills": skills, "projects": projects}
    years = _detect_years(resume)
    if years:
        summary["years_hint"] = years
    return summary


# ---------------------------------------------------------------------------
# Grounding context + JD keyword extraction
# ---------------------------------------------------------------------------

JD_STOPWORDS = {
    "岗位", "职责", "要求", "工作", "负责", "能力", "相关", "以上", "优先",
    "熟悉", "熟练", "了解", "具备", "良好", "团队", "公司", "我们", "以及",
    "包括", "能够", "经验", "任职", "描述", "职位", "and", "the", "for",
    "with", "you", "our", "will", "have", "are", "team", "work", "role",
    "job", "responsibilities", "requirements",
}

JD_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z+#.]{2,}|[一-鿿]{2,6}")


def extract_jd_keywords(jd: str, company_info: str, limit: int = 6) -> List[str]:
    text = " ".join(part for part in (jd, company_info) if part)
    if not text.strip():
        return []
    counts: Dict[str, int] = {}
    first_seen: Dict[str, int] = {}
    for idx, token in enumerate(JD_TOKEN_RE.findall(text)):
        key = token.strip()
        if not key or key.lower() in JD_STOPWORDS:
            continue
        if key not in counts:
            first_seen[key] = idx
        counts[key] = counts.get(key, 0) + 1
    # Rank by frequency, then first-seen order (stable, deterministic).
    ranked = sorted(counts, key=lambda k: (-counts[k], first_seen[k]))
    return ranked[:limit]


def build_context(obj: Dict[str, Any], summary: Dict[str, Any]) -> Dict[str, Any]:
    position = obj["position"]
    company = obj.get("company")
    jd = str(obj.get("jd") or "")
    company_info = str(obj.get("company_info") or "")

    skills = summary["skills"]
    projects = summary["projects"]
    jd_keywords = extract_jd_keywords(jd, company_info)

    def project_at(idx: int) -> Dict[str, Any]:
        if idx < len(projects):
            return projects[idx]
        return {"name": "你简历中的核心项目", "bullets": []}

    return {
        "position": position,
        "company": company,
        "company_disp": company or "我们公司",
        "skills": skills,
        "skill_str": "、".join(skills[:3]) if skills else "我的核心技术栈",
        "projects": projects,
        "proj0": project_at(0),
        "proj1": project_at(1),
        "jd_keywords": jd_keywords,
        "jd_kw_str": "、".join(jd_keywords[:3]) if jd_keywords else "",
        "has_jd": bool(jd_keywords),
    }


def project_narrative(ctx: Dict[str, Any], proj: Dict[str, Any]) -> str:
    """First-person narrative built from a project's actual resume bullets."""
    name = proj["name"]
    bullets = proj["bullets"]
    if bullets:
        body = "；".join(bullets[:4]).rstrip("。") + "。"
    else:
        body = "【补充你在该项目中的具体职责、做法与技术选型】。"
    return (
        f"在【{name}】这个项目里，我主要负责其中的核心工作。具体来说，{body}"
        f"这个过程中我主要用到了 {ctx['skill_str']}。"
        f"最终交付的结果是【补充具体数字，例如性能提升 X%、服务 N 位用户 / 完成 M 个模块】。"
    )


# ---------------------------------------------------------------------------
# Question banks (per round) — grounded in the parsed resume / JD
# ---------------------------------------------------------------------------

def bank_hr(ctx: Dict[str, Any]) -> List[Dict[str, str]]:
    pos, comp, sk = ctx["position"], ctx["company_disp"], ctx["skill_str"]
    p0 = ctx["proj0"]
    specs = [
        {
            "question": f"你为什么想应聘{comp}的【{pos}】这个岗位？",
            "competency": "求职动机与岗位理解",
            "rationale": f"HR 想确认你对 {pos} 岗位和公司有真实的了解，而不是海投。",
            "answer_tips": "把『公司/岗位吸引点』和『你已有的能力』连起来，落到一个具体动机上。",
            "model_answer": (
                f"我关注{comp}和 {pos} 这个方向已经有一段时间【补充你了解到的公司业务/产品亮点】。"
                f"我目前的核心能力集中在 {sk}，在【{p0['name']}】中我{ '把这些能力落到了实处' if p0['bullets'] else '积累了相关经验' }。"
                f"我认为这些经验和 {pos} 的要求高度契合，所以很希望加入。"
            ),
        },
        {
            "question": f"从简历看你有 {sk} 方面的经验，你觉得这些和【{pos}】的匹配点在哪里？",
            "competency": "岗位匹配度与自我认知",
            "rationale": "考察你能否把自己的经历翻译成岗位需要的价值。",
            "answer_tips": "挑 2-3 个最贴合岗位的能力点，各配一个简历里的例子。",
            "model_answer": (
                f"我认为最匹配的有两点：一是 {sk} 相关的硬技能，"
                f"我在【{p0['name']}】中直接用到过；二是【补充一个软性/协作能力】。"
                f"这两点正好对应 {pos} 日常最需要的能力，所以我相信能较快上手。"
            ),
        },
        {
            "question": f"你未来 3-5 年的职业规划是什么？这个【{pos}】岗位如何契合你的规划？",
            "competency": "职业规划与稳定性",
            "rationale": "HR 想判断岗位是否在你的成长路径上，评估稳定性。",
            "answer_tips": "给一个和岗位方向一致的成长路径，避免和岗位无关的规划。",
            "model_answer": (
                f"我的规划是在 {pos} 这个方向上先把 {sk} 打扎实，"
                f"像在【{p0['name']}】里那样独立负责更完整的模块；"
                f"再往后希望能带小团队 / 负责更核心的方向【补充你更具体的目标】。"
                f"这个岗位正好是这条路径上的关键一步。"
            ),
        },
        {
            "question": f"请做个自我介绍，重点讲和【{pos}】最相关的经历。",
            "competency": "结构化表达与重点提炼",
            "rationale": "开场高频题，考察你能否快速讲清与岗位相关的亮点。",
            "answer_tips": "用『背景—核心能力—代表项目—与岗位的关联』四段式，控制在 1-2 分钟。",
            "model_answer": (
                f"您好，我目前的方向是 {pos}，核心能力是 {sk}。"
                f"最能代表我的是【{p0['name']}】这个项目——{project_narrative(ctx, p0)} "
                f"这段经历和贵司 {pos} 的要求很贴合，这也是我来应聘的原因。"
            ),
        },
        {
            "question": "你期望的薪资范围是多少？能接受的到岗时间是？",
            "competency": "事务性沟通与预期管理",
            "rationale": "确认双方在薪资与时间上的预期是否匹配。",
            "answer_tips": "给一个基于市场调研的区间，并说明可谈；到岗时间给出真实档期。",
            "model_answer": (
                "我期望的月薪区间大致是【补充你的期望区间】，具体可以结合岗位职责和整体包再谈。"
                "到岗时间方面，我大约需要【补充你的离职/交接周期，如 2 周 / 1 个月】。"
            ),
        },
        {
            "question": f"在【{p0['name']}】里你和团队 / 跨部门是怎么协作的？遇到分歧怎么处理？",
            "competency": "协作与冲突处理",
            "rationale": "考察文化匹配与团队协作能力，用你真实项目验证。",
            "answer_tips": "讲一个具体分歧场景，突出你如何对齐目标、用数据/事实推动共识。",
            "model_answer": (
                f"在【{p0['name']}】里我需要和【补充协作方，如产品/后端/测试】频繁配合。"
                f"有一次我们在【补充分歧点】上有分歧，我的做法是先回到共同目标，"
                f"再用【补充数据/方案对比】把讨论拉回事实层面，最终达成一致并顺利落地。"
            ),
        },
    ]
    return specs


def bank_ability_coding(ctx: Dict[str, Any]) -> List[Dict[str, str]]:
    pos, sk = ctx["position"], ctx["skill_str"]
    skills = ctx["skills"]
    s0 = skills[0] if skills else "你最擅长的核心技术"
    p0 = ctx["proj0"]
    specs = [
        {
            "question": f"你在简历里提到熟悉【{s0}】，能讲讲它的核心原理，以及你踩过的坑吗？",
            "competency": f"{s0} 的深度掌握",
            "rationale": f"{s0} 是你写在简历上的技能，面试官会就此确认真实深度。",
            "answer_tips": "从原理讲到一个真实踩坑/优化案例，体现你不是只会用 API。",
            "model_answer": (
                f"我对 {s0} 的理解是【补充其核心原理/机制】。"
                f"在【{p0['name']}】里我用它解决了【补充具体问题】，"
                f"其中踩过的一个坑是【补充具体的坑与排查过程】，最后通过【补充解决办法】解决。"
            ),
        },
        {
            "question": f"给你一道和 {s0} 相关的编码题：请实现一个能满足【{pos}】常见需求的功能（例如高频调用下的缓存/去重/限流其一），说说思路与时间空间复杂度。",
            "competency": "编码能力与复杂度分析",
            "rationale": f"直接考察 {pos} 需要的动手编码与工程权衡能力。",
            "answer_tips": "先讲清输入输出与边界，再给数据结构选择与复杂度，最后提优化点。",
            "model_answer": (
                "我会先明确输入输出和边界条件，然后选择【补充数据结构，如哈希表/堆/滑动窗口】，"
                "核心思路是【补充算法思路】，时间复杂度约 O(【补充】)、空间复杂度约 O(【补充】)。"
                "如果数据量再大，我会考虑【补充优化，如分片/异步/预计算】。"
            ),
        },
        {
            "question": f"在【{p0['name']}】里你用 {sk} 解决了什么技术问题？如果重来你会怎么优化？",
            "competency": "工程落地与复盘能力",
            "rationale": "把技能问题落到你真实项目上，验证技能与经历一致。",
            "answer_tips": "讲清『问题—方案—结果』，再给一个有取舍的优化方向。",
            "model_answer": project_narrative(ctx, p0) + " 如果重来，我会在【补充可优化点，如架构/性能/可维护性】上做得更好。",
        },
        {
            "question": "你如何保证自己写的代码质量、性能和可维护性？在项目里具体是怎么做的？",
            "competency": "工程规范与质量意识",
            "rationale": "考察是否有可持续的工程习惯，而不仅是把功能跑通。",
            "answer_tips": "落到具体实践：评审、测试覆盖、监控、性能基准等，各举一例。",
            "model_answer": (
                f"我主要靠几件事：一是【补充规范，如 code review / 单测覆盖】，"
                f"二是【补充性能保障，如压测/监控/告警】。"
                f"在【{p0['name']}】里我具体做了【补充一个真实例子】，效果是【补充结果指标】。"
            ),
        },
        {
            "question": "线上出现问题时，你排查和定位的流程是怎样的？举一个你简历里的例子。",
            "competency": "问题定位与线上稳定性",
            "rationale": "线上排障能力是硬技能面的高频考点。",
            "answer_tips": "给一个可复用的排查链路（现象→监控/日志→假设→验证→修复→复盘）。",
            "model_answer": (
                f"我的排查流程是：先看现象和影响面，再顺着监控/日志缩小范围，"
                f"提出假设并逐一验证，定位后先止血再根治，最后复盘。"
                f"在【{p0['name']}】里我遇到过【补充一次真实线上问题】，就是这样定位并解决的。"
            ),
        },
        {
            "question": "讲讲你最近学的一个新技术或工具，你是怎么快速上手并用到工作里的？",
            "competency": "学习能力与技术敏感度",
            "rationale": "考察持续学习能力和把新技术转化为产出的能力。",
            "answer_tips": "突出学习方法 + 一个真实落地场景，别只说『看了文档』。",
            "model_answer": (
                "我最近在学【补充新技术/工具】。我的方法是先跑通官方示例、再读核心原理，"
                "然后找一个真实场景练手——我把它用在了【补充你的项目/场景】，"
                "带来的改善是【补充结果】。"
            ),
        },
    ]
    if ctx["has_jd"]:
        specs.append({
            "question": f"岗位 JD 里提到【{ctx['jd_kw_str']}】，你在这方面的相关经验是什么？",
            "competency": "岗位关键技术匹配度",
            "rationale": "直接对齐 JD 的关键技术要求，验证你与岗位的契合度。",
            "answer_tips": "针对 JD 关键词逐个给出简历中的对应经历，没有的坦诚说明学习计划。",
            "model_answer": (
                f"关于 {ctx['jd_kw_str']}，我在【{p0['name']}】里有直接相关的经验："
                f"【补充你在这些关键词上的具体做法】。"
                f"对于我经验相对少的部分，我的补齐计划是【补充学习/迁移路径】。"
            ),
        })
    return specs


def bank_ability_project(ctx: Dict[str, Any]) -> List[Dict[str, str]]:
    p0, p1 = ctx["proj0"], ctx["proj1"]
    specs = [
        {
            "question": f"请深入讲讲你在【{p0['name']}】里负责的部分，遇到的最大技术难点是什么，你怎么解决的？",
            "competency": "项目深度与技术攻坚",
            "rationale": f"【{p0['name']}】是你简历里的重点项目，面试官会深挖以判断真实贡献。",
            "answer_tips": "聚焦一个最硬的难点，讲清楚『为什么难—你怎么拆解—结果』。",
            "model_answer": project_narrative(ctx, p0) + " 其中最大的难点是【补充最难的技术点】，我通过【补充解决思路】把它解决了。",
        },
        {
            "question": f"【{p0['name']}】的整体架构 / 方案是怎样的？为什么这么设计？有没有其他备选方案？",
            "competency": "系统设计与技术选型",
            "rationale": "考察你对项目全局的掌控和技术选型背后的权衡。",
            "answer_tips": "画出主链路，讲清关键选型的取舍，并对比一个被否掉的备选方案。",
            "model_answer": (
                f"【{p0['name']}】的整体链路大致是【补充架构：数据/服务/存储如何流转】。"
                f"我们这么设计是因为【补充设计目标，如高并发/低延迟/可扩展】。"
                f"当时也考虑过【补充备选方案】，但因为【补充取舍理由】没有采用。"
            ),
        },
        {
            "question": f"在【{p0['name']}】中，哪个决策是你主导的？结果如何？如果失败你会怎么复盘？",
            "competency": "主人翁意识与决策复盘",
            "rationale": "区分『参与者』和『主导者』，看你是否为结果负责。",
            "answer_tips": "选一个你真正拍板的决策，讲清判断依据、结果与复盘机制。",
            "model_answer": (
                f"在【{p0['name']}】里，由我主导的决策是【补充你拍板的决策】。"
                f"我的判断依据是【补充依据/数据】，最终结果是【补充结果，量化更好】。"
                f"如果它失败了，我会从【补充复盘维度】去归因并调整。"
            ),
        },
        {
            "question": f"和【{p0['name']}】相比，你在【{p1['name']}】中的角色和贡献有什么不同？",
            "competency": "经历对比与成长轨迹",
            "rationale": "通过对比两个项目，看你的能力是否有递进和不同侧重。",
            "answer_tips": "点明两个项目在职责/难度/你的成长上的差异，别重复同一套话。",
            "model_answer": (
                f"在【{p0['name']}】里我更多是【补充角色，如执行/攻坚】；"
                f"到了【{p1['name']}】我承担了【补充更进一步的角色，如设计/协调】。"
                f"这个变化体现了我在【补充能力维度】上的成长。"
            ),
        },
        {
            "question": f"【{p0['name']}】里你是如何量化自己的产出和价值的？用了哪些指标？",
            "competency": "结果导向与量化意识",
            "rationale": "面试官希望看到可衡量的贡献，而非泛泛而谈。",
            "answer_tips": "给出前后对比的数字（性能、效率、收入、缺陷率等），没有就给估算口径。",
            "model_answer": (
                f"我主要用【补充指标，如响应时间/吞吐/转化率/缺陷率】来衡量。"
                f"在【{p0['name']}】中，这些指标从【补充改造前数值】提升/优化到了【补充改造后数值】。"
            ),
        },
        {
            "question": f"如果让你现在重做【{p0['name']}】，你会在哪些地方做不同的选择？",
            "competency": "反思能力与技术判断",
            "rationale": "看你是否能跳出当时的局限，形成更成熟的判断。",
            "answer_tips": "给 1-2 个有理有据的改进点，说明当时为何没那样做。",
            "model_answer": (
                f"我会在【补充改进点，如架构/技术选型/协作方式】上做不同选择。"
                f"当时受限于【补充约束，如时间/资源/认知】才做了折中；"
                f"现在我更倾向【补充新的做法及理由】。"
            ),
        },
    ]
    return specs


def bank_business(ctx: Dict[str, Any]) -> List[Dict[str, str]]:
    pos, comp = ctx["position"], ctx["company_disp"]
    p0 = ctx["proj0"]
    specs = [
        {
            "question": f"结合你在【{p0['name']}】的经验，如果{comp}要在【{pos}】方向做一个新业务，你会怎么切入？",
            "competency": "业务理解与落地路径",
            "rationale": "把项目经验迁移到公司业务场景，考察业务 sense。",
            "answer_tips": "用『看清目标—找到抓手—小步验证—放大』的结构，别只谈技术。",
            "model_answer": (
                f"我会先弄清这个新业务要的核心指标是什么，再从【{p0['name']}】里可复用的能力切入——"
                f"比如【补充可迁移的能力/经验】。先做一个小范围的验证【补充 MVP 设想】，"
                f"跑通后再放大投入。这样能控制风险，也能快速拿到反馈。"
            ),
        },
        {
            "question": f"假设产品上线后核心指标（如转化/留存/收入）下降了 20%，作为【{pos}】你会怎么定位原因并推动解决？",
            "competency": "业务问题拆解与数据驱动",
            "rationale": "经典业务场景题，考察你面对『你会怎么做』时的结构化思路。",
            "answer_tips": "先拆指标（分渠道/分人群/分环节），再定位归因，最后给行动与验证。",
            "model_answer": (
                "我会先把这 20% 拆开看：是全量下降还是某个渠道/人群/环节？"
                "然后结合数据定位到最可能的原因【补充你会看的具体维度】，"
                "提出假设并做小实验验证，确认后推动修复，并持续盯指标看是否回升。"
            ),
        },
        {
            "question": f"你怎么理解【{pos}】这个岗位在{comp}业务里创造的价值？",
            "competency": "价值认知与业务视角",
            "rationale": "看你能否跳出执行视角，理解岗位对业务的贡献。",
            "answer_tips": "把岗位工作和公司赚钱/增长/体验的链路连起来。",
            "model_answer": (
                f"我理解 {pos} 的价值在于【补充岗位对业务的核心贡献，如效率/增长/体验/成本】。"
                f"它最终会影响到【补充公司关心的业务指标】。我过去在【{p0['name']}】就是围绕类似目标做事的。"
            ),
        },
        {
            "question": f"如果资源有限（人力/时间/预算都不够），你会怎么对【{p0['name']}】这类需求做优先级取舍？",
            "competency": "优先级判断与资源权衡",
            "rationale": "业务面重点考察在约束下做取舍的能力。",
            "answer_tips": "给一个排序标准（价值 vs 成本 / 是否阻塞），并敢于砍需求。",
            "model_answer": (
                "我会按『价值 / 成本』和『是否阻塞主目标』来排序，先做投入产出比最高、"
                "且卡住整体的那部分，其余的明确延后或砍掉。"
                f"在【{p0['name']}】里我就做过类似取舍：【补充一次真实的优先级决策】。"
            ),
        },
        {
            "question": "当业务方和技术/产品的诉求发生冲突时，你会怎么权衡？举一个你经历过的例子。",
            "competency": "跨角色权衡与沟通",
            "rationale": "业务面常考跨角色协作时的判断与推动力。",
            "answer_tips": "回到共同目标 + 用数据/成本说话，给出一个能落地的折中。",
            "model_answer": (
                "我会先把双方拉回共同目标，再把各自诉求换算成对业务指标和成本的影响，"
                "用事实而不是立场来讨论，最后给一个双方都能接受的折中方案。"
                f"在【{p0['name']}】里我处理过一次这样的冲突：【补充具体例子与结果】。"
            ),
        },
        {
            "question": f"给你{comp}业务里的一个真实问题：如何在不明显增加成本的前提下提升【{pos}】方向的关键指标？你会怎么做？",
            "competency": "业务方案设计",
            "rationale": "开放式业务命题，考察方案的结构性与可执行性。",
            "answer_tips": "先定义『关键指标』，再给 2-3 个低成本抓手并说明验证方式。",
            "model_answer": (
                "我会先明确这里的关键指标到底是哪一个，然后找低成本的抓手："
                "比如【补充抓手 1】和【补充抓手 2】，都属于优化现有流程、不需要大投入的改动。"
                "每个抓手我都会先小范围验证，有效再推广。"
            ),
        },
    ]
    if ctx["has_jd"]:
        specs.append({
            "question": f"在【{ctx['jd_kw_str']}】这个业务场景下，你会重点关注哪些指标？为什么？",
            "competency": "业务指标体系认知",
            "rationale": "结合 JD/公司信息中的业务关键词，考察你的指标 sense。",
            "answer_tips": "把关键词对应到北极星指标 + 几个过程指标，并说明因果关系。",
            "model_answer": (
                f"针对 {ctx['jd_kw_str']}，我会先盯一个北极星指标【补充】，"
                f"再看几个过程指标【补充】，因为它们能提前反映结果的变化，"
                f"方便我在数据变差之前就介入。"
            ),
        })
    return specs


def bank_ceo(ctx: Dict[str, Any]) -> List[Dict[str, str]]:
    pos, comp = ctx["position"], ctx["company_disp"]
    p0 = ctx["proj0"]
    specs = [
        {
            "question": f"你为什么选择加入{comp}，而不是其他机会？",
            "competency": "选择动机与价值观匹配",
            "rationale": "CEO 想听到你和公司使命/方向的真实契合，而非套话。",
            "answer_tips": "把个人追求和公司的方向对齐，给一个真实、具体的理由。",
            "model_answer": (
                f"最吸引我的是{comp}在【补充你认同的公司方向/价值】上的选择，"
                f"这和我想做的事一致。结合我在【{p0['name']}】里积累的能力，"
                f"我相信能在 {pos} 上真正做出贡献，而不只是找一份工作。"
            ),
        },
        {
            "question": f"如果给你更大的空间和资源，你想在【{pos}】这个方向上做成一件什么事？",
            "competency": "视野与野心",
            "rationale": "考察你是否有超越执行层的想象力和目标感。",
            "answer_tips": "给一个既有野心又落地的目标，并说明第一步怎么走。",
            "model_answer": (
                f"我想做成【补充一个有野心但具体的目标】。"
                f"它值得做是因为【补充对业务/用户的意义】。"
                f"第一步我会从【补充可落地的切入点】开始，先拿到一个能证明方向的结果。"
            ),
        },
        {
            "question": f"讲一件你主动担当、超出职责范围把事情推动成功的经历。",
            "competency": "主人翁意识（Ownership）",
            "rationale": "CEO 面最看重 ownership——你是否会主动补位、扛事。",
            "answer_tips": "选一个你本可以不做、但主动扛下并拿到结果的例子。",
            "model_answer": (
                f"在【{p0['name']}】里，有件事本来不在我的职责范围内——【补充那件事】。"
                f"但我判断它会影响整体结果，就主动扛了下来，做了【补充你的具体行动】，"
                f"最后【补充结果】。这件事让我更相信主动担当的价值。"
            ),
        },
        {
            "question": "你做过的最艰难的一个判断或取舍是什么？现在回看你会怎么评价？",
            "competency": "判断力与自我认知",
            "rationale": "看你在信息不全、压力大时的决策质量和反思能力。",
            "answer_tips": "讲清当时的两难、你的取舍依据，以及事后诚实的复盘。",
            "model_answer": (
                "最艰难的一次是【补充两难的决策场景】。当时信息不全，我基于【补充判断依据】做了取舍。"
                "现在回看，这个决定【补充对/错/一半对】，如果重来我会【补充调整】。"
            ),
        },
        {
            "question": "你觉得我们这个行业/业务未来 3-5 年最大的变化和机会是什么？",
            "competency": "行业洞察与前瞻",
            "rationale": "考察你是否对所在赛道有独立思考，而非只埋头做事。",
            "answer_tips": "给一个有依据的判断 + 说明它对公司/岗位意味着什么机会。",
            "model_answer": (
                "我判断未来最大的变化是【补充你对行业趋势的看法】。"
                "对我们来说，这意味着【补充由此带来的机会/风险】。"
                f"落到 {pos} 这个岗位，我认为可以提前在【补充方向】上布局。"
            ),
        },
        {
            "question": "为什么我们应该选你，而不是另一个背景相似的候选人？你最不可替代的地方是什么？",
            "competency": "差异化竞争力",
            "rationale": "逼你提炼出真正的独特价值，考察自我定位的清晰度。",
            "answer_tips": "给一个别人难以复制的组合能力，并用简历里的证据支撑。",
            "model_answer": (
                f"我最不可替代的是【补充你独特的能力组合，如某技术 + 某业务理解 + 某性格特质】。"
                f"这一点在【{p0['name']}】里得到过验证——{'我做出了别人不容易复制的结果' if p0['bullets'] else '【补充能体现这一组合的例子】'}。"
                f"这种组合正是 {pos} 需要、又不容易招到的。"
            ),
        },
    ]
    return specs


BANKS = {
    "hr": bank_hr,
    "ability_coding": bank_ability_coding,
    "ability_project": bank_ability_project,
    "business": bank_business,
    "ceo": bank_ceo,
}


# ---------------------------------------------------------------------------
# Modes
# ---------------------------------------------------------------------------

def _require_text(obj: Dict[str, Any], field: str) -> str:
    value = obj.get(field)
    if not isinstance(value, str) or value.strip() == "":
        raise SkillError("BAD_INPUT", f"'{field}' is required and must be a non-empty string.")
    return value


def mode_plan(obj: Dict[str, Any]) -> Dict[str, Any]:
    resume = _require_text(obj, "resume")
    position = _require_text(obj, "position")
    summary = parse_resume(resume)
    rounds = [
        {"id": rid, "name_cn": meta["name_cn"], "desc": meta["desc"]}
        for rid, meta in ROUNDS.items()
    ]
    return {
        "position": position,
        "company": obj.get("company"),
        "rounds": rounds,
        "resume_summary": summary,
        "guidance": PLAN_GUIDANCE,
    }


def _seeded_order(count: int, resume: str, round_id: str) -> List[int]:
    """Deterministic rotation of indices, seeded by sha256(resume + round)."""
    digest = hashlib.sha256((resume + "\x00" + round_id).encode("utf-8")).hexdigest()
    seed = int(digest, 16)
    start = seed % count if count else 0
    return [(start + i) % count for i in range(count)]


def mode_round(obj: Dict[str, Any]) -> Dict[str, Any]:
    resume = _require_text(obj, "resume")
    position = _require_text(obj, "position")
    round_id = obj.get("round")
    if not isinstance(round_id, str) or round_id not in ROUNDS:
        raise SkillError(
            "BAD_INPUT",
            f"'round' must be one of: {', '.join(ROUNDS.keys())}.",
        )

    num_questions = obj.get("num_questions", 5)
    if isinstance(num_questions, bool) or not isinstance(num_questions, int):
        raise SkillError("BAD_INPUT", "'num_questions' must be an integer.")
    if num_questions < 1:
        raise SkillError("BAD_INPUT", "'num_questions' must be >= 1.")

    show_model_answers = obj.get("show_model_answers", False)
    if not isinstance(show_model_answers, bool):
        raise SkillError("BAD_INPUT", "'show_model_answers' must be a boolean.")

    summary = parse_resume(resume)
    ctx = build_context(obj, summary)

    bank = BANKS[round_id](ctx)
    order = _seeded_order(len(bank), resume, round_id)
    selected = [bank[i] for i in order[: min(num_questions, len(bank))]]

    questions: List[Dict[str, Any]] = []
    for idx, spec in enumerate(selected, start=1):
        question: Dict[str, Any] = {
            "id": f"q{idx}",
            "question": spec["question"],
            "competency": spec["competency"],
            "rationale": spec["rationale"],
            "answer_tips": spec["answer_tips"],
        }
        if show_model_answers:
            question["model_answer"] = spec["model_answer"]
        questions.append(question)

    data: Dict[str, Any] = {
        "round": round_id,
        "name_cn": ROUNDS[round_id]["name_cn"],
        "position": position,
        "company": ctx["company"],
        "questions": questions,
    }
    if show_model_answers:
        data["note"] = MODEL_ANSWER_NOTE
    return data


# ---------------------------------------------------------------------------
# Dispatch / envelope
# ---------------------------------------------------------------------------

DISPATCH = {
    "plan": mode_plan,
    "round": mode_round,
}


def run(obj: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(obj, dict):
        raise SkillError("BAD_INPUT", "Input must be a single JSON object.")
    mode = obj.get("mode")
    if mode is None:
        raise SkillError("BAD_INPUT", "Missing required field 'mode'.")
    if mode not in VALID_MODES:
        raise SkillError(
            "UNKNOWN_MODE",
            f"Unknown mode '{mode}'. Expected one of: {', '.join(VALID_MODES)}.",
        )
    data = DISPATCH[mode](obj)
    return {
        "ok": True,
        "skill": SKILL_NAME,
        "version": SKILL_VERSION,
        "mode": mode,
        "data": data,
    }


def read_input(path: Optional[str]) -> Dict[str, Any]:
    if path:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                raw = fh.read()
        except OSError as exc:
            raise SkillError("BAD_INPUT", f"Could not read input file: {exc}")
    else:
        raw = sys.stdin.read()
    if raw.strip() == "":
        raise SkillError("BAD_INPUT", "No input provided (empty stdin/file).")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SkillError("BAD_INPUT", f"Input is not valid JSON: {exc}")


def emit_error(code: str, message: str) -> None:
    envelope = {
        "ok": False,
        "skill": SKILL_NAME,
        "version": SKILL_VERSION,
        "error": {"code": code, "message": message},
    }
    print(json.dumps(envelope, ensure_ascii=False))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="interview_simulator.py",
        description=(
            "FinChip Studio interview-simulator: plan an interview or generate "
            "resume-grounded questions (+ optional first-person model answers)."
        ),
    )
    parser.add_argument(
        "input",
        nargs="?",
        default=None,
        help="Path to a JSON input file. If omitted, the JSON object is read from stdin.",
    )
    try:
        args = parser.parse_args(argv)
        obj = read_input(args.input)
        result = run(obj)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except SkillError as exc:
        emit_error(exc.code, exc.message)
        return 1
    except Exception as exc:  # noqa: BLE001 - never leak a traceback
        emit_error("INTERNAL", f"Unexpected error: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
