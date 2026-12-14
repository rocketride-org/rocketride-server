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

import os
import ast
import inspect  # used to filter kwargs by constructor signature
from depends import depends

requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)

# Load what we need
from typing import List, Dict, Any, Mapping
import langchain_text_splitters
from langchain_text_splitters import TextSplitter
from rocketlib import monitorStatus


def _named_parameters(signature: inspect.Signature) -> set:
    """The parameters a constructor takes by name: neither ``self`` nor its ``*args`` or ``**kwargs``."""
    return {
        name
        for name, parameter in signature.parameters.items()
        if name != 'self' and parameter.kind not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
    }


class PreProcessor:
    """
    The preprocessor class cleans and splits text.
    """

    _preprocessor: TextSplitter

    # conservative token estimator configuration (no transformers import)
    _bytes_per_token: float = 3.0  # conservative default; lower => safer (more tokens estimated)

    def _estimate_tokens(self, text: str) -> int:
        """Estimate token count without importing HF. Conservative by design."""
        # Use UTF-8 byte length; divide by configured bytes/token; ceil to avoid underestimation.
        byte_len = len(text.encode('utf-8'))
        # Avoid division by zero and ensure at least 1 token for non-empty text
        est = int((byte_len + self._bytes_per_token - 1) // self._bytes_per_token)
        return max(est, 1) if text else 0

    def _getEmbeddingLength(self, text: str):
        """
        Determine the number of tokens required for the given string.
        """
        if self._mode == 'strlen':
            # Estimates strlen
            return len(text)
        elif self._mode == 'tokens':
            # Estimates token count using byte-length approximation
            # route through the conservative estimator
            return self._estimate_tokens(text)

    def _parseSeparators(self, user_input: str):
        """
        Parse a quoted, comma-separated string into a list of actual separator strings.
        """
        try:
            # Convert user input into a list
            separators = ast.literal_eval(f'[{user_input}]')

            # Ensure all separators are strings
            if not all(isinstance(s, str) for s in separators):
                raise ValueError('All elements must be strings.')

            return separators
        except (SyntaxError, ValueError) as e:
            raise ValueError(f'Invalid input format: {e}')

    # Keep only kwargs accepted by the target class constructor
    def _filter_kwargs_for(self, cls, kwargs: Dict[str, Any]) -> Dict[str, Any]:
        """
        Filter kwargs so that only parameters accepted by cls.__init__ are passed.

        This prevents 'unexpected keyword argument' errors across splitters.
        LangChain's splitters name only their own options and pass
        ``chunk_size``, ``chunk_overlap`` and ``length_function`` on to
        ``TextSplitter`` through ``**kwargs``; filtering by the constructor's
        names alone dropped the sizes and left its defaults (4000 characters,
        an overlap of 200, ``len``). A constructor that takes ``**kwargs`` is
        given its own named options and ``TextSplitter.__init__``'s, read from
        that signature, and nothing else, so no option reaches ``TextSplitter``
        that it does not take.
        """
        try:
            signature = inspect.signature(cls.__init__)
            params = _named_parameters(signature)
            if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values()):
                params |= _named_parameters(inspect.signature(TextSplitter.__init__))
            return {k: v for k, v in kwargs.items() if k in params}
        except (ValueError, TypeError):
            # If signature cannot be inspected, return kwargs as-is
            return kwargs

    def _getSplitter(self, provider: str, config: Dict[str, Any]):
        """
        Dynamically loads the text splitter from LangChain based on the provided configuration.
        """
        # The splitter class is the selector; its branch holds the class's own options
        splitter = config['splitter']

        # The options to pass on: everything but the selector and the size settings
        classConfig = {
            key: value for key, value in config.items() if key not in {'splitter', 'mode', 'strlen', 'tokens'}
        }

        # Output some status
        monitorStatus(f'Loading preprocessor {provider}/{splitter}')

        try:
            SplitterClass = getattr(langchain_text_splitters, splitter)
        except AttributeError:
            raise Exception(f"Splitter '{splitter}' not found in LangChain")

        # A splitter that needs its own package or model gets it before it is built
        if splitter == 'NLTKTextSplitter':
            requirements = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'nltk.txt')
            depends(requirements)

            import nltk

            # Ensure required NLTK resources
            try:
                nltk.data.find('tokenizers/punkt')
            except LookupError:
                nltk.download('punkt')
            # NLTK 3.9+ sometimes needs punkt_tab too
            try:
                nltk.data.find('tokenizers/punkt_tab')
            except LookupError:
                try:
                    nltk.download('punkt_tab')
                except Exception:
                    pass

        elif splitter == 'SpacyTextSplitter':
            requirements = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'spacy.txt')
            depends(requirements)
            import spacy
            from spacy.cli import download

            # The pipeline the splitter loads, downloaded first when it is missing
            pipeline = classConfig.get('model', 'en_core_web_sm')
            try:
                spacy.load(pipeline)
            except OSError:
                download(pipeline)
                spacy.load(pipeline)

        # Create and return the splitter
        kwargs = self._splitter_kwargs(splitter, classConfig)
        splitter_instance = SplitterClass(**self._filter_kwargs_for(SplitterClass, kwargs))
        monitorStatus(f'Loading preprocessor complete {provider}/{splitter}')
        return splitter_instance

    def _splitter_kwargs(self, splitter: str, classConfig: Mapping) -> Dict[str, Any]:
        """
        The arguments the node builds one splitter with: the size, the overlap and the measure, then its own options.

        Args:
            splitter: The splitter class's name (the node's selector).
            classConfig: The splitter branch's own options (separators, separator, language, model).

        Returns:
            The arguments, before ``_filter_kwargs_for`` keeps those the class takes.

        Raises:
            ValueError: The separators the options give do not parse.
        """
        kwargs: Dict[str, Any] = dict(
            chunk_overlap=0,
            chunk_size=self._splitSize,
            length_function=self._getEmbeddingLength,
        )

        if splitter == 'RecursiveCharacterTextSplitter':
            sep = classConfig.get('separators', '')
            if sep:
                separators = self._parseSeparators(sep)
                if not separators:
                    raise ValueError(f'Invalid separators specified {sep}')
                kwargs['separators'] = separators

        elif splitter == 'CharacterTextSplitter':
            sep = classConfig.get('separator', '')
            if sep:
                separators = self._parseSeparators(sep)
                if not separators or len(separators) != 1:
                    raise ValueError(f'Invalid separators specified {sep}')
                kwargs['separator'] = separators[0]

        elif splitter in ('MarkdownTextSplitter', 'LatexTextSplitter'):
            kwargs['keep_separator'] = True

        elif splitter == 'NLTKTextSplitter':
            # Allow language override if provided (e.g., "english", "spanish")
            if 'language' in classConfig:
                kwargs['language'] = classConfig['language']

        elif splitter == 'SpacyTextSplitter':
            kwargs['pipeline'] = classConfig.get('model', 'en_core_web_sm')

        return kwargs

    def __init__(self, provider: str, config: Mapping):
        """
        Initialize the preprocessor with the provider and one call's resolved settings.

        Args:
            provider: The node's logical type.
            config: The call's settings (splitter, mode, strlen, tokens and the splitter's options).
        """
        # Init the base

        # The measuring mode decides which size setting applies
        self._mode = config['mode']
        self._splitSize = int(config['strlen'] if self._mode == 'strlen' else config['tokens'])

        # Bind the splitter
        self._preprocessor = self._getSplitter(provider, config)

    # Process a document by splitting it into chunks
    def process(self, text: str, path: str = None) -> List[str]:
        # The splitter measures chunks with _getEmbeddingLength (characters or estimated tokens)
        return self._preprocessor.split_text(text)
