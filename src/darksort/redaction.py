import re

USER_DIR = re.compile(r"(?i)\b[A-Z]:[\\/]+Users[\\/]+[^\\/\r\n\"']+|/(?:home|Users)/[^/\s\"']+")
BEARER = re.compile(r"(?i)\bBearer[ \t]+[^\s,;\"'<>]+")
PRIVATE_HEADER = re.compile(r'''(?im)(\b(?:set-cookie|cookie|authorization|x-api-key)["']?[ \t]*:[ \t]*)[^\r\n]+''')
SECRET_ASSIGNMENT = re.compile(
    r"""(?ix)
    (\b(?:api[-_ ]?(?:key|token)|apikey|access[-_ ]?token|refresh[-_ ]?token|
       client[-_ ]?secret|authorization|password|passwd|cookie|set-cookie|token)\b["']?[ \t]*[:=][ \t]*)
    (?:"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*'|[^\r\n;,]+)
    """
)
KNOWN_SECRET = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|eyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]+){2})")
LOCAL_PATH = re.compile(
    r"""(?i)(?<![a-z0-9_])(?:[A-Z]:[\\/]|\\\\|/(?:home|users|mnt|tmp|var|opt)/|<(?:用户目录|数据目录)>[\\/])[^\r\n"'<>|;,]*"""
)
URL_CREDENTIAL = re.compile(r"(?i)(https?://)[^/\s@]+@")


def redact(text: str, secret: str = "") -> str:
    if secret:
        text = text.replace(secret, "<已隐藏>")
    text = PRIVATE_HEADER.sub(r"\1<已隐藏>", text)
    text = BEARER.sub("Bearer <已隐藏>", text)
    text = SECRET_ASSIGNMENT.sub(r"\1<已隐藏>", text)
    text = KNOWN_SECRET.sub("<已隐藏>", text)
    return USER_DIR.sub("<用户目录>", text).replace("\x00", "")


def redact_diagnostic_text(text: str, secret: str = "") -> str:
    return redact(URL_CREDENTIAL.sub(r"\1<已隐藏>@", LOCAL_PATH.sub("<本地路径>", text)), secret)
