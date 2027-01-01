"""Who a session of the tools is for. This is the only place that decides the role.

A provider is asked once, when a session starts. Afterwards the role is fixed, and no tool, no input
and no text can change it.

Today only LocalProgram exists: a program on this computer says for which role it starts the
session. It proves nothing, so no network address may ever start a session with it. The login of
phase 7 will be a second provider, which takes the role from a checked sign-in.
"""

from dataclasses import dataclass
from typing import Protocol

from copilot.permissions import Permissions


class NoSessionError(Exception):
    """Nobody knows who is asking, so there is no session."""


@dataclass(frozen=True, slots=True)
class Identity:
    role: str


class IdentityProvider(Protocol):
    def identify(self) -> Identity:
        """The identity from a trusted place, or NoSessionError."""


@dataclass(frozen=True, slots=True)
class LocalProgram:
    """A program on this computer that names the role itself."""

    role: str | None

    def identify(self) -> Identity:
        if not self.role:
            raise NoSessionError("a session needs a role")
        return Identity(self.role)


def check_identity(provider: IdentityProvider, permissions: Permissions) -> Identity:
    identity = provider.identify()
    if not isinstance(identity.role, str) or identity.role not in permissions.roles:
        raise NoSessionError("a session needs one of the known roles")
    return identity
