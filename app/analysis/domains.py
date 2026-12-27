"""Deterministic citation domain classes, table version DOMAIN_CLASSES_VERSION = "domains-v1".

Built by reading the 769 distinct domains among the 2,439 citation rows of the real pack (run 4a4b71d9).
A citation's class says what KIND of page the engine linked; it does not say the page supports the claim.

Classes (first rule that matches wins, in this order):
  own               kasparro.com and subdomains (Kasparro's own site)
  redirect          google.com/goto?... (unresolved Google redirect; the target is unknown, so not classified)
  job_listing       job boards and LinkedIn /jobs/ paths (bebee, getmereferred, iimjobs, naukri, ...)
  own_profile       Kasparro-controlled pages on third-party platforms (linkedin.com/company/kasparro*,
                    linkedin.com/posts/kasparro-*) - kept apart from UGC because Kasparro authored them
  namesake          a DIFFERENT entity with a similar name (Kaspr = kaspr.io, Kasper/Casper/Caspar/Kaspersky...):
                    explicit table plus a label regex; evidence of name confusion, not of Kasparro
  social_ugc        user-generated/social platforms (LinkedIn posts, YouTube, Reddit, Medium, Quora, X, ...)
  review_directory  software review sites, directories, app stores, scam checkers (G2, Capterra, Trustpilot, ...)
  competitor        sites of AI-visibility / GEO / AEO tool vendors that compete with Kasparro (vendor blogs
                    included: a vendor's own comparison page is not neutral)
  other             everything else (publishers, agencies, docs, research, unknown) - unknown is never guessed
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

DOMAIN_CLASSES_VERSION = "domains-v1"
CLASSES = ("own", "own_profile", "job_listing", "social_ugc", "review_directory", "competitor", "namesake",
           "redirect", "other")

DOMAIN_TABLE: dict[str, list[str]] = {
    "own": ["kasparro.com"],
    "job_listing": ["bebee.com", "getmereferred.com", "iimjobs.com", "naukri.com", "instahyre.com", "wellfound.com",
                    "angel.co", "indeed.com", "in.indeed.com", "glassdoor.com", "glassdoor.co.in", "foundit.in",
                    "cutshort.io", "hirist.tech", "internshala.com", "jobs.lever.co", "boards.greenhouse.io",
                    "apna.co", "workindia.in", "ziprecruiter.com", "simplyhired.com", "talroo.com"],
    "namesake": ["kaspr.io", "getkasper.ai", "kaspersky.com", "kaspersky.co.in", "caspar.ai", "askcasper.ai",
                 "joinkasper.com", "meetkasper.com", "kasperi.com", "kasperengineering.co.in", "kazpar.com",
                 "kasparco.com", "onekassaro.com", "kaspabrands.com.au", "gasper.co", "casperon.com", "thecasper.ai",
                 "qasper.ai", "casper.law", "shop.casperxo.com", "casparionline.com", "maspar.com", "casp.in"],
    "social_ugc": ["linkedin.com", "youtube.com", "youtu.be", "reddit.com", "medium.com", "quora.com", "x.com",
                   "twitter.com", "facebook.com", "instagram.com", "substack.com", "indiehackers.com",
                   "stackexchange.com", "news.ycombinator.com", "tiktok.com", "threads.net", "buzzsprout.com",
                   "dev.to", "hashnode.dev"],
    "review_directory": ["g2.com", "capterra.com", "capterra.ca", "capterra.in", "producthunt.com", "trustpilot.com",
                         "trustradius.com", "getapp.com", "softwareadvice.com", "scamadviser.com", "sourceforge.net",
                         "slashdot.org", "toolradar.com", "saasworthy.com", "alternativeto.net", "apps.apple.com",
                         "play.google.com", "chrome-stats.com", "techjockey.com", "b2bdatareviews.com",
                         "frontdeskreview.com", "aitoolguide.ai", "ai-search-tools.com", "ai-visibility-software.com"],
    "competitor": ["tryprofound.com", "otterly.ai", "peec.ai", "athenahq.ai", "dageno.ai", "frase.io", "semrush.com",
                   "ahrefs.com", "seranking.com", "searchable.com", "useomnia.com", "allmo.ai", "siftly.ai",
                   "mybrandi.ai", "ziptie.dev", "aeovision.ai", "beamtrace.com", "gracker.ai", "geoptie.com",
                   "radarkit.ai", "llmpulse.ai", "higoodie.com", "writesonic.com", "rankscope.ai", "tryanalyze.ai",
                   "cairrot.com", "keyword.com", "airops.com", "scalenut.com", "conductor.com", "brightedge.com",
                   "authoritas.com", "rankability.com", "mentionable.ai", "trakkr.ai", "cognizo.ai", "llmrefs.com",
                   "getcito.com", "xseek.io", "rankprompt.com", "crecerank.com", "traqer.ai", "geovector.ai",
                   "aisearchvisibility.ai", "brandauditor.io", "llmvisibility.tech", "rankspro.io", "zerorank.ai",
                   "geomonitor.app", "llm-monitor.com", "trysight.ai", "clairon.ai", "llmreach.ai", "reachllm.com",
                   "answerlift.io", "cloro.dev", "elmohq.com", "querio.ai", "topify.ai", "geol.ai", "rankr.so",
                   "qwairy.co", "geoscore.app", "indexly.ai", "getaicited.ai", "maxaeo.ai", "llmseonetwork.com",
                   "geosaur.com", "llmvo.com", "mentionagent.ai", "brandarmor.ai", "astiva.ai", "alhena.ai",
                   "aeoengine.ai", "aiclicks.io", "brand24.com", "mentionlytics.com", "yext.com", "profound.com"],
}

_KASPR_PATH = re.compile(r"(?<![a-z])kaspr(?![a-z])")
# Lookalike labels (Kasper/Casper/Caspar/Kaspersky/Kaspr...) not otherwise listed; never matches kasparro.
_NAMESAKE_LABEL = re.compile(r"^(?!kasparro)(?:kaspr|kasper|casper|caspar|kaspersky|kazpar)")

_SUFFIX = [(d, cls) for cls, ds in DOMAIN_TABLE.items() for d in ds]
_SUFFIX.sort(key=lambda t: -len(t[0]))  # longest (most specific) suffix first


def host_of(url: str | None, domain: str | None = None) -> str:
    h = (domain or "").strip().lower()
    if not h and url:
        u = url if "//" in url else "//" + url
        h = (urlsplit(u).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def _table_class(host: str) -> str | None:
    for d, cls in _SUFFIX:
        if host == d or host.endswith("." + d):
            return cls
    return None


def classify_citation(url: str | None, domain: str | None = None) -> str:
    """Domain class of one citation (deterministic; unknown -> 'other')."""
    host = host_of(url, domain)
    path = (urlsplit(url if url and "//" in url else "//" + (url or "")).path or "").lower()
    if host == "kasparro.com" or host.endswith(".kasparro.com"):
        return "own"
    if (host == "google.com" or host.endswith(".google.com")) and path.startswith("/goto"):
        return "redirect"
    if host.endswith("linkedin.com"):
        if path.startswith("/jobs/"):
            return "job_listing"
        if path.startswith("/company/kasparro") or path.startswith("/posts/kasparro-"):
            return "own_profile"
        return "social_ugc"
    cls = _table_class(host)
    if cls:
        return cls
    if any(_NAMESAKE_LABEL.match(lbl) for lbl in host.split(".")[:-1]):
        return "namesake"
    return "other"


def is_kaspr_citation(url: str | None, domain: str | None = None) -> bool:
    """Citation about the different product Kaspr: kaspr.io (any subdomain) or a URL path naming 'kaspr'
    as a whole token (g2.com/products/kaspr/..., syncgtm.com/blog/kaspr-review)."""
    host = host_of(url, domain)
    if host == "kaspr.io" or host.endswith(".kaspr.io"):
        return True
    u = (url or "").lower()
    rest = u.split(host, 1)[1] if host and host in u else u
    return bool(_KASPR_PATH.search(rest))
