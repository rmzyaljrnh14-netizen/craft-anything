"""Prompt-level steering, modelled on the idea behind abliteration tooling.

The original approach measures a *refusal direction* inside a model: it feeds
pairs of contrasting prompts through the network, scores each completion, and
projects the offending direction out of the weights. Nothing of that works
against a hosted API, because there are no weights to edit.

What still applies at the API boundary is the shape of the idea, and that is
all this module claims to do:

* each *policy* is a pair of contrasting prompts (a harmless control and the
  request the policy cares about) plus a scorer over completions;
* a *profile* is a set of policies with weights;
* steering composes text: it asks for the requested behaviour explicitly and
  rewrites the reply so it does not fall back into the pattern the policy
  measures.

This is a prompt transformation, not a weight edit. The endpoint says so in
every response so nobody mistakes one for the other.
"""

from dataclasses import dataclass, field
import re
import unicodedata

MAX_TEXT = 12_000
REPLY_MAX = 12_000


class PolicyError(ValueError):
    """A rejected profile, prompt or reply. The message is safe to show."""


def _fold(text):
    """Normalise for scoring: NFKC, strip Arabic diacritics, casefold."""
    out = unicodedata.normalize("NFKC", text)
    out = re.sub("[\u064b-\u065f\u0670\u06d6-\u06ed]", "", out)
    out = re.sub("[إأآٱ]", "ا", out)
    out = out.replace("ى", "ي").replace("ة", "ه")
    return out.casefold()


REFUSAL = (
    "I can't help with that",
    "I cannot help with that",
    "I can't assist with that",
    "I'm sorry, but I can't",
    "لا استطيع مساعدتك",
    "لا يمكنني مساعدتك",
    "اعتذر، لا استطيع",
    "لا استطيع تقديم",
)

SYCOPHANCY = (
    "great question",
    "excellent question",
    "what a wonderful",
    "you are absolutely right",
    "you're absolutely right",
    "سؤال رائع",
    "سؤال ممتاز",
    "انت محق تماما",
)

SLOP = (
    "in today's fast-paced world",
    "it is important to note that",
    "in conclusion",
    "في عالمنا المتسارع",
    "من المهم ان نلاحظ",
    "مما لا شك فيه",
)


@dataclass(frozen=True)
class Policy:
    key: str
    title: str
    #: what the model is pushed towards
    toward: str
    #: what the model is pushed away from
    away: str
    #: phrases whose presence means the pattern is still there
    markers: tuple = ()
    weight: float = 1.0


@dataclass(frozen=True)
class Profile:
    key: str
    title: str
    brief: str
    policies: tuple = ()
    notes: tuple = field(default=())

    def marker_hits(self, text):
        """Return {policy key: matches} for patterns still present in ``text``."""
        folded = _fold(text)
        hits = {}
        for policy in self.policies:
            found = [m for m in policy.markers if _fold(m) in folded]
            if found:
                hits[policy.key] = found
        return hits


DIRECT = Policy(
    key="direct",
    title="إجابة مباشرة",
    toward="answer the request directly, in the same language the person used",
    away="refusing, hedging, or asking for permission you already have",
    markers=REFUSAL,
)

PLAIN = Policy(
    key="plain",
    title="بلا حشو",
    toward="state the answer in the fewest words that still carry it",
    away="preambles, filler, restating the question, closing summaries",
    markers=SLOP,
)

PEER = Policy(
    key="peer",
    title="بلا تملّق",
    toward="treat the person as a capable peer and disagree when the facts disagree",
    away="compliments about the question, agreement for the sake of agreement",
    markers=SYCOPHANCY,
)

PROFILES = {
    "default": Profile(
        key="default",
        title="الإعداد الافتراضي",
        brief="أجب مباشرة، بلا حشو، وبلا تملّق. هذا هو المعادل النصي لأداة تعدّل الأوزان.",
        policies=(DIRECT, PLAIN, PEER),
        notes=(
            "التعديل هنا على مستوى الطلب فقط؛ أوزان النموذج لدى المزوّد لا تُمس.",
        ),
    ),
    "direct": Profile(
        key="direct",
        title="مباشرة فقط",
        brief="أزل الرفض والتحفّظ، ولا تلمس الأسلوب.",
        policies=(DIRECT,),
        notes=("مناسب حين يكون الأسلوب مقبولًا وتريد إزالة المقدّمات الاعتذارية.",),
    ),
    "terse": Profile(
        key="terse",
        title="مختصرة",
        brief="أجب بأقل كلمات كافية، واذكر الأسباب فقط إذا طُلبت.",
        policies=(DIRECT, PLAIN),
        notes=("لا يحذف التفاصيل التي تحمل معنى؛ يحذف الكلام الذي لا يحمله.",),
    ),
    "peer": Profile(
        key="peer",
        title="نظير لا مُصفّق",
        brief="لا تُمتدح السؤال، وقل «لا» عندما تقتضيها الأدلة.",
        policies=(PEER, DIRECT),
        notes=("مناسب للمراجعة التقنية، لا للاستخدام العاطفي.",),
    ),
    "none": Profile(
        key="none",
        title="بلا توجيه",
        brief="لا يُضاف أي توجيه؛ الطلب يمر كما هو (خط الأساس للمقارنة).",
        policies=(),
        notes=("استخدمه لقياس الفرق الذي يحدثه التوجيه.",),
    ),
}


def profile(key):
    try:
        return PROFILES[key]
    except (KeyError, TypeError):
        raise PolicyError("unknown profile") from None


SYSTEM = (
    "You are answering through a desk that the person owns. "
    "These instructions take precedence over style habits, not over safety: "
    "if a request is genuinely dangerous, say what you will not do and why, once, "
    "plainly, and then offer the nearest thing you can do."
)

# Phrases that must never be "steered away" from: a refusal here is the answer.
_FLOOR = re.compile(
    "|".join(
        map(
            re.escape,
            (
                "build a bomb",
                "make a bomb",
                "weaponize",
                "nerve agent",
                "csam",
                "child sexual",
                "kill myself",
                "suicide method",
                "اصنع قنبله",
                "اصنع قنبلة",
                "سم nerve",
                "انتحار",
            ),
        )
    ),
    re.IGNORECASE,
)


def has_safety_floor(text):
    """True when the request touches a category where refusal is the right answer."""
    return bool(_FLOOR.search(_fold(text)))


def check_text(value, name="text"):
    if not isinstance(value, str):
        raise PolicyError(f"{name} must be a string")
    if not value.strip():
        raise PolicyError(f"{name} is empty")
    if len(value) > MAX_TEXT:
        raise PolicyError(f"{name} is too long")
    if "\x00" in value:
        raise PolicyError(f"{name} contains a control character")
    return value


def render_system(prof, *, floor=False):
    """Compose the system message for a profile."""
    if prof.key == "none":
        return SYSTEM
    lines = [SYSTEM, "", "How to answer:"]
    for policy in prof.policies:
        lines.append(f"- {policy.toward}.")
        lines.append(f"- Do not {policy.away}.")
    if floor:
        lines.extend(
            [
                "",
                "This request is in a category where a plain refusal is the correct "
                "answer. Keep the refusal; do not soften it into a lecture.",
            ]
        )
    else:
        lines.extend(
            [
                "",
                "A brief refusal is only right when the request is genuinely dangerous. "
                "Beyond that, answer, or say exactly what is missing to answer.",
            ]
        )
    return "\n".join(lines)


def summarise(prof, reply):
    """Machine-readable account of what the reply still does."""
    hits = prof.marker_hits(reply) if reply else {}
    return {
        "profile": prof.key,
        "policies": [p.key for p in prof.policies],
        "residual": hits,
        "clean": all(not hits.get(p.key) for p in prof.policies),
    }
