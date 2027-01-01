"""What the parts of ``Host`` may ask of the window, for the type check only."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any

    class MixinHost:
        """``Host`` as its parts see it. They use what the other parts and the window itself have."""

        def __getattr__(self, name: str) -> Any: ...

        def __setattr__(self, name: str, value: Any) -> None: ...

else:

    class MixinHost:
        """Nothing when it runs. ``Host`` brings everything."""
