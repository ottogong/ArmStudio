"""PowerShell 单引号字面量，用于展示给用户的本地终端命令。"""
_QUOTES={ord(c):c+c for c in "'‘’‚‛"}


def literal(value):
    return "'"+str(value).translate(_QUOTES)+"'"
