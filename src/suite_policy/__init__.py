"""A test policy held by pytest rather than by care.

The rules and why each exists are in the package's README. The package's own tests keep one
planted violation per rule.
"""

from suite_policy.network import OutboundConnectionRefused, is_installed

__all__ = ["OutboundConnectionRefused", "is_installed"]
