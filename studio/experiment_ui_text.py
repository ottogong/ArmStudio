"""实验控件和离线配置校验共用主程序的语言表。"""
from .interface_resources import catalog, text


def label(key, language="zh", **values):
    resource = "batch." + key
    return text(resource, language, **values) if resource in catalog() else key
