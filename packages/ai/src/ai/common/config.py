import json5
import re
import sys
import os
from typing import Dict, Any
from rocketlib import warning

# A ${...} in a credential value. Nothing fills one: a pipeline holding one is refused
# before it runs, but a node can still be handed the text another way (the engine's
# validation of a pipeline as written, a connection's stored field).
_PLACEHOLDER = re.compile(r'\$\{([^}]*)\}')


class UnresolvedCredentialError(ValueError):
    """A credential holds a ``${...}`` placeholder in place of its value."""


def check_credential_resolved(logicalType: str, field: str, value: Any) -> None:
    """Raise a clear error when a credential holds a ``${...}`` placeholder in place of its value.

    Without this the placeholder text is sent to the provider as the credential, and
    the user sees the provider's "invalid API key" reply instead of what is wrong.
    Call it on the effective config value, right where the credential is used, so a
    node that a run never starts is not checked.

    Args:
        logicalType: The node's logical type, for the message (e.g. 'llm_openai').
        field: The config field that holds the credential (e.g. 'apikey').
        value: The config value. Anything but a string passes.

    Raises:
        UnresolvedCredentialError: The value contains ``${...}``.
    """
    if not isinstance(value, str):
        return
    placeholder = _PLACEHOLDER.search(value)
    if placeholder:
        # No '*' in this message: the engine splits error text on it.
        raise UnresolvedCredentialError(
            f'{logicalType}: {field} is set to {placeholder.group(0)}, a placeholder that is never filled. '
            'Enter the key itself in the node settings or in its connection.'
        )


def warn_if_credential_unresolved(logicalType: str, field: str, value: Any) -> bool:
    """For a save-time check: warn and return True when the credential is a ``${...}`` placeholder.

    The caller returns without its probe request, which would send the placeholder to
    the provider as the key. Arguments are those of ``check_credential_resolved``.
    """
    try:
        check_credential_resolved(logicalType, field, value)
    except UnresolvedCredentialError as e:
        warning(str(e))
        return True
    return False


class Config:
    """
    Loads and parses the aiconfig.json file (deprecated).
    """

    _config: Dict[str, Any] | None = None

    @staticmethod
    def getModelCacheFolder():
        """
        Get the model cache folder.

        This is where we will store the models.
        """
        # Get the base directory
        base = sys.base_exec_prefix

        # Get the models folder
        folder = base + '/' + 'models'

        # If it does not exist, create it
        if not os.path.exists(folder):
            # Create the directory
            os.makedirs(folder)

        # Return it
        return folder

    @staticmethod
    def getConfig(force_reload=False) -> Dict:
        """
        Read the aiconfig.json file and returns a dictionary with the values.

        Args:
                force_reload (bool, optional): If set to true,
                the config file will be read from disk even if
                it has already been loaded.

        Returns:
                Dict: Configuration dictionary
        """
        # If it is already loaded, return it
        if Config._config is not None and not force_reload:
            return Config._config

        # Get the path
        path = os.path.dirname(os.path.abspath(__file__))

        # Build the config file name
        configPath = os.path.join(path, '..', 'aiconfig.json')

        # Read the json file
        with open(configPath) as f:
            jsonStr = f.read()
            f.close()

        # parse JSON object as a dictionary
        Config._config = json5.loads(jsonStr)

        # Return the config
        return Config._config
