"""启动器和看板共用的桌面平台检查。"""
import sys


def supported():
    if sys.platform == "darwin":
        return True
    if sys.platform == "win32":
        version = sys.getwindowsversion()
        # Windows 10 和 11 均使用 NT 10.0。product_type 1 表示工作站。
        return version.major == 10 and version.product_type == 1
    return False


UNSUPPORTED = "InternAgent 仅支持 Windows 10、Windows 11 和 macOS 电脑。"
