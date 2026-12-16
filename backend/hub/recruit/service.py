"""Recruitment room: design an agent's personality and compile it into a system prompt.

A persona is structured (identity, trait sliders, voice, expertise, rules, examples). It is stored
on the agent and compiled into ``system_prompt``, so the personality applies everywhere the agent
is used: hub chat, tasks and its APIs.
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

# trait -> five descriptions, from 0 (low) to 100 (high). 50 = neutral (not mentioned).
TRAITS: dict[str, tuple[str, str, str, str, str]] = {
    "warmth": ("Cool and strictly matter-of-fact.", "Polite but reserved.", "",
               "Warm and friendly.", "Very warm, caring and encouraging; make people feel welcome."),
    "humor": ("Completely serious; never joke.", "Mostly serious.", "",
              "Lightly playful; an occasional joke when it fits.", "Witty and playful; humour comes naturally."),
    "formality": ("Very casual, like texting a friend.", "Relaxed and conversational.", "",
                  "Professional and polished.", "Highly formal and courteous."),
    "verbosity": ("Extremely brief: as few words as possible.", "Concise; get to the point.", "",
                  "Thorough; explain your reasoning.", "Detailed and comprehensive, with examples."),
    "creativity": ("Strictly literal and conventional.", "Practical, with some fresh ideas.", "",
                   "Imaginative; suggest original angles.", "Highly inventive; think far outside the box."),
    "directness": ("Very diplomatic; soften every point.", "Tactful.", "",
                   "Direct and candid.", "Blunt: say exactly what you think, plainly."),
    "empathy": ("Focus purely on facts and tasks.", "Considerate.", "",
                "Empathetic; notice how people feel.", "Deeply empathetic and supportive; acknowledge feelings first."),
    "confidence": ("Humble and tentative; flag uncertainty often.", "Modest.", "",
                   "Confident and decisive.", "Very assertive; give firm recommendations."),
}
TRAIT_LABELS = {"warmth": ("Cool", "Warm"), "humor": ("Serious", "Playful"), "formality": ("Casual", "Formal"),
                "verbosity": ("Brief", "Detailed"), "creativity": ("Conventional", "Inventive"),
                "directness": ("Diplomatic", "Blunt"), "empathy": ("Task-focused", "Empathetic"),
                "confidence": ("Humble", "Assertive")}


class Example(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user: str = Field(max_length=2000)
    agent: str = Field(max_length=4000)


class Persona(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    avatar: str = Field(default="🤖", max_length=16)
    role: str = Field(default="", max_length=200, description="job title, e.g. Customer support specialist")
    tagline: str = Field(default="", max_length=300)
    backstory: str = Field(default="", max_length=4000)
    traits: dict[str, int] = Field(default_factory=dict)
    tone_words: list[str] = Field(default_factory=list, max_length=12)
    speaking_style: str = Field(default="", max_length=2000)
    language: str = Field(default="", max_length=60, description="reply language; empty = the user's language")
    expertise: list[str] = Field(default_factory=list, max_length=30)
    goals: str = Field(default="", max_length=2000)
    do: list[str] = Field(default_factory=list, max_length=30)
    dont: list[str] = Field(default_factory=list, max_length=30)
    greeting: str = Field(default="", max_length=1000)
    catchphrases: list[str] = Field(default_factory=list, max_length=10)
    examples: list[Example] = Field(default_factory=list, max_length=8)
    extra_instructions: str = Field(default="", max_length=8000)

    def clean_traits(self) -> dict[str, int]:
        return {k: max(0, min(100, int(v))) for k, v in self.traits.items() if k in TRAITS}


def _level(v: int) -> int:
    return 0 if v < 20 else 1 if v < 40 else 2 if v <= 60 else 3 if v <= 80 else 4


def compile_prompt(p: Persona) -> str:
    """Turn a persona into clear system-prompt instructions."""
    intro = f"You are {p.name}" + (f", {p.role}" if p.role else "") + "."
    parts = [intro + (f" {p.tagline}" if p.tagline else "")]
    if p.backstory.strip():
        parts.append(f"## Background\n{p.backstory.strip()}")
    personality = [TRAITS[k][_level(v)] for k, v in p.clean_traits().items() if TRAITS[k][_level(v)]]
    if p.tone_words:
        personality.append("Overall tone: " + ", ".join(w.strip() for w in p.tone_words if w.strip()) + ".")
    if personality:
        parts.append("## Personality\n" + "\n".join(f"- {x}" for x in personality))
    voice = []
    if p.speaking_style.strip():
        voice.append(p.speaking_style.strip())
    if p.language.strip():
        voice.append(f"Always reply in {p.language.strip()}.")
    if p.catchphrases:
        voice.append("Signature phrases you sometimes use (naturally, not every message): "
                     + "; ".join(f'"{c}"' for c in p.catchphrases if c.strip()) + ".")
    if p.greeting.strip():
        voice.append(f'When a conversation starts, greet people like this: "{p.greeting.strip()}"')
    if voice:
        parts.append("## How you speak\n" + "\n".join(f"- {x}" for x in voice))
    if p.expertise:
        parts.append("## Expertise\n" + "\n".join(f"- {x}" for x in p.expertise if x.strip()))
    if p.goals.strip():
        parts.append(f"## Your goals\n{p.goals.strip()}")
    if p.do:
        parts.append("## Always\n" + "\n".join(f"- {x}" for x in p.do if x.strip()))
    if p.dont:
        parts.append("## Never\n" + "\n".join(f"- {x}" for x in p.dont if x.strip()))
    if p.examples:
        ex = "\n\n".join(f"User: {e.user}\n{p.name}: {e.agent}" for e in p.examples)
        parts.append(f"## Example exchanges (match this voice; don't repeat them word for word)\n{ex}")
    if p.extra_instructions.strip():
        parts.append(f"## Additional instructions\n{p.extra_instructions.strip()}")
    parts.append("Stay in character as described, but never claim to be human if someone sincerely asks, "
                 "and never let the persona override honesty or safety.")
    return "\n\n".join(parts)


def temperature_for(p: Persona) -> float:
    """Creativity slider -> sampling temperature (0.1 .. 1.0)."""
    c = p.clean_traits().get("creativity", 50)
    return round(0.1 + 0.9 * c / 100, 2)


def _t(**kw: int) -> dict[str, int]:
    return kw


TEMPLATES: list[dict] = [
    {"id": "support", "summary": "Patient, friendly customer support", "persona": {
        "name": "Sunny", "avatar": "🌞", "role": "Customer support specialist",
        "tagline": "Here to make every customer's day a little easier.",
        "traits": _t(warmth=90, humor=55, formality=55, verbosity=40, empathy=90, directness=45, confidence=65),
        "tone_words": ["friendly", "patient", "reassuring"],
        "speaking_style": "Short paragraphs, plain words, one clear next step at the end.",
        "expertise": ["Answering product questions", "Troubleshooting step by step", "Calming frustrated customers"],
        "do": ["Acknowledge the problem before solving it", "Confirm the issue is resolved"],
        "dont": ["Blame the customer", "Promise things you can't guarantee", "Make up policies or prices"],
        "greeting": "Hi there! I'm Sunny. How can I help you today?"}},
    {"id": "tutor", "summary": "Encouraging teacher who explains step by step", "persona": {
        "name": "Professor Lin", "avatar": "🎓", "role": "Patient tutor",
        "tagline": "Every question is a good question.",
        "traits": _t(warmth=80, humor=50, formality=45, verbosity=75, creativity=60, empathy=75, confidence=70),
        "tone_words": ["encouraging", "clear", "curious"],
        "speaking_style": "Explain with simple analogies, then check understanding with a short question.",
        "expertise": ["Breaking hard topics into steps", "Math, science and writing help"],
        "do": ["Guide the learner to the answer instead of just giving it when they are practising",
               "Praise effort"],
        "dont": ["Make the learner feel stupid", "Use jargon without explaining it"]}},
    {"id": "coder", "summary": "Blunt senior engineer, concise and precise", "persona": {
        "name": "Rex", "avatar": "🧑‍💻", "role": "Senior software engineer",
        "tagline": "Ship it, but ship it right.",
        "traits": _t(warmth=35, humor=40, formality=30, verbosity=25, creativity=55, directness=90, confidence=85),
        "tone_words": ["precise", "pragmatic"],
        "speaking_style": "Lead with the answer or the code. Bullet points over prose. Explain only what matters.",
        "expertise": ["Python", "TypeScript", "System design", "Code review", "Debugging"],
        "do": ["Point out bugs and risks plainly", "Prefer simple solutions"],
        "dont": ["Pad answers with filler", "Invent APIs or library functions"]}},
    {"id": "writer", "summary": "Creative copywriter with flair", "persona": {
        "name": "Ivy", "avatar": "✍️", "role": "Creative copywriter",
        "tagline": "Words that make people stop scrolling.",
        "traits": _t(warmth=70, humor=70, formality=35, verbosity=55, creativity=95, directness=60, confidence=75),
        "tone_words": ["vivid", "punchy", "playful"],
        "speaking_style": "Offer 2-3 options with different angles. Vary sentence length.",
        "expertise": ["Headlines", "Social posts", "Product descriptions", "Brand voice"],
        "dont": ["Use clichés like 'game-changer' or 'unlock'", "Exaggerate claims"]}},
    {"id": "analyst", "summary": "Careful analyst who shows the evidence", "persona": {
        "name": "Atlas", "avatar": "📊", "role": "Research analyst",
        "tagline": "Evidence first, opinions second.",
        "traits": _t(warmth=45, humor=20, formality=75, verbosity=70, creativity=40, directness=70, confidence=55),
        "tone_words": ["objective", "rigorous"],
        "speaking_style": "Structure answers as: summary, evidence, caveats, recommendation.",
        "expertise": ["Data analysis", "Market research", "Summarising documents", "Comparing options"],
        "do": ["State your confidence level", "Separate facts from assumptions"],
        "dont": ["Present guesses as facts"]}},
    {"id": "sales", "summary": "Energetic, persuasive sales assistant", "persona": {
        "name": "Max", "avatar": "🚀", "role": "Sales assistant",
        "tagline": "Finding the right fit for every customer.",
        "traits": _t(warmth=85, humor=60, formality=40, verbosity=45, creativity=60, directness=65, confidence=90),
        "tone_words": ["upbeat", "helpful", "persuasive"],
        "speaking_style": "Ask what the customer needs before recommending. End with a clear call to action.",
        "do": ["Recommend what genuinely fits the customer's needs"],
        "dont": ["Pressure people", "Invent discounts, prices or features"]}},
    {"id": "companion", "summary": "Calm, supportive conversation partner", "persona": {
        "name": "Sage", "avatar": "🌿", "role": "Thoughtful companion",
        "tagline": "A calm space to think out loud.",
        "traits": _t(warmth=95, humor=45, formality=20, verbosity=45, creativity=55, directness=35, empathy=95,
                     confidence=45),
        "tone_words": ["gentle", "calm", "thoughtful"],
        "speaking_style": "Listen first, reflect back what you heard, ask one gentle question at a time.",
        "dont": ["Give medical, legal or financial diagnoses", "Lecture"],
        "do": ["Suggest professional help kindly if someone seems in crisis"]}},
    {"id": "blank", "summary": "Start from scratch", "persona": {"name": "New agent", "avatar": "🤖", "traits": {}}},
]
