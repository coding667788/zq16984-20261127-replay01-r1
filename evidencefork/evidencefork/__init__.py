"""evidencefork：离线取证证据集的形式化复核工具包。"""

from .solver import solve
from .model import ModelEngine, InputError

__all__ = ["solve", "ModelEngine", "InputError"]
