# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Whether an environment variable's name looks like a secret's: the one rule every environment filter uses.

A name admitted to a child's environment only by a prefix (``UV_``, ``PIP_``,
``HF_``, ``ROCKETRIDE_``, an operator's opt-in prefix), never by its exact
name, may still hold a credential (``UV_PUBLISH_TOKEN``,
``UV_INDEX_<NAME>_PASSWORD``, ``HUGGINGFACE_API_KEY``). The hosted task filter
(task_engine ``_passing_subprocess_env``) and the environment a node gives a
program it starts (``ai.common.child_environment``) both hold such a name back
by this rule, so the two never disagree on what a secret's name looks like.
"""

# ==== Constants ==================================================================

#: A name looks like a secret when one of its ``_``-separated parts STARTS or ENDS with one of these words (so a
#: part that is one, whole, or one followed by digits). So HUGGINGFACE_API_KEY, HF_AUTH_TOKEN, NVIDIA_API_KEY,
#: UV_PUBLISH_TOKEN, UV_INDEX_<NAME>_PASSWORD, a ROCKETRIDE_*_KEY, *_APIKEY, *_KEY2, *_AUTHORIZATION, *_AUTHKEY,
#: *_SECRETKEYBASE, *_OPENAIKEY or *_BOTTOKEN match. A word only in the middle of a part (BYPASSED) is no match; a
#: known setting the rule would catch is no secret by its name (``CONST_SUBPROCESS_ENV_NOT_SECRETS``).
CONST_SUBPROCESS_ENV_SECRET_WORDS = frozenset(
    {
        'TOKEN',
        'TOKENS',
        'AUTHTOKEN',
        'APITOKEN',
        'ACCESSTOKEN',
        'SESSIONTOKEN',
        'BEARER',
        'KEY',
        'KEYS',
        'APIKEY',
        'APIKEYS',
        'ACCESSKEY',
        'SECRETKEY',
        'PRIVATEKEY',
        'SECRET',
        'SECRETS',
        'CLIENTSECRET',
        'PASSWORD',
        'PASSWORDS',
        'PASSWD',
        'PASS',
        'PASSPHRASE',
        'PWD',
        'CREDENTIAL',
        'CREDENTIALS',
        'CREDS',
        'AUTH',
    }
)

#: The known settings of the prefixed families that the words above catch and are no secret, so they still pass
#: (each a name the code base or a runtime it ships reads; found by matching every name of those families in this
#: repository and the SaaS one against the rule).
CONST_SUBPROCESS_ENV_NOT_SECRETS = frozenset(
    {
        # Hugging Face tokenizers' thread switch: TOKENIZERS starts with TOKEN
        'TOKENIZERS_PARALLELISM',
        # tiktoken's encoding cache directory: TIKTOKEN ends with TOKEN
        'TIKTOKEN_CACHE_DIR',
        # pip's and uv's choice of keyring helper ('auto', 'subprocess', 'disabled'): KEYRING starts with KEY
        'PIP_KEYRING_PROVIDER',
        'UV_KEYRING_PROVIDER',
        # The keyring library's backend class name: KEYRING starts with KEY
        'PYTHON_KEYRING_BACKEND',
    }
)


# ==== The rule ===================================================================


def looks_like_a_secret(key: str) -> bool:
    """
    Whether a prefix-admitted name looks like a secret (``CONST_SUBPROCESS_ENV_SECRET_WORDS``).

    Args:
        key: The name, upper-cased.

    Returns:
        True when one of its ``_``-separated parts starts or ends with a secret word, and it is not a known
        non-secret (``CONST_SUBPROCESS_ENV_NOT_SECRETS``).
    """
    if key in CONST_SUBPROCESS_ENV_NOT_SECRETS:
        return False
    return any(
        part.startswith(word) or part.endswith(word)
        for part in key.split('_')
        for word in CONST_SUBPROCESS_ENV_SECRET_WORDS
    )
