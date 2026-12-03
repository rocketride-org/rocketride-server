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

from typing import Any, Dict, Optional

from rocketlib import Entry, IInstanceBase
from .IGlobal import IGlobal
from .anonymize import clean_entity_types


class IInstance(IInstanceBase):
    IGlobal: IGlobal  # Reference to a global context providing recognizer functionality

    def _redaction(self) -> Dict[str, Any]:
        """
        This call's redaction: the style ('mask' or 'token') and the mask character.

        Returns:
            The keyword arguments ``process`` and ``handleClassifications`` take.
        """
        settings = self.settings
        return {'redaction_style': settings.redactionStyle, 'anonymize_char': settings.anonymizeChar}

    #
    # Current object context properties
    #
    target_object_text: str = ''
    has_classifications: bool = False
    _anonymize_error: Optional[BaseException] = None
    # True while the object holds input no flush has answered. open() sets it, so
    # an object's first flush emits even when no text arrived, as the node always did
    _unflushed: bool = True

    def open(self, object: Entry):
        """Start an object: no text, no classifications, no failure, and one flush owed."""
        # Drop whatever the previous object left
        self.target_object_text = ''
        self.has_classifications = False
        self._anonymize_error = None

        # The object's first flush emits its (possibly empty) redacted text
        self._unflushed = True

    def writeText(self, text: str):
        """Collect text for the next flush; the raw text is not passed downstream."""
        # Collect the text; only non-empty text owes a flush
        self.target_object_text = self.target_object_text + text
        if text:
            self._unflushed = True

        # Prevent further writeText, Anonymization would resume the writeText lane at flush
        self.preventDefault()

    def writeClassifications(self, classifications: dict, classificationPolicy: dict, classificationRules: dict):
        """Redact the collected text by the classifications' spans; a failure is kept so flush emits nothing."""
        # Classifications are input too: the next flush answers them
        self.has_classifications = True
        self._unflushed = True
        try:
            # The call's redaction is read inside the guard: a setting that does
            # not resolve leaves the text unredacted just as a failed prediction does.
            self.target_object_text = self.IGlobal.recognizer.handleClassifications(
                classifications, self.target_object_text, classificationPolicy, classificationRules, **self._redaction()
            )
        except Exception as exc:
            self._anonymize_error = exc
            raise

    def flush(self):
        """Redact the text collected since the last flush and emit it, then start collecting anew.

        A flush may run more than once per object. One with nothing collected
        since the previous flush emits nothing; after a failed
        ``writeClassifications`` the flush raises and emits nothing, since the
        text it holds is still unredacted. Classification spans are offsets into
        the text collected since the previous flush: a producer of
        classifications that flushes more than once must count from there too.
        """
        # Nothing arrived since the last flush: there is nothing to redact or emit
        if not self._unflushed:
            return

        # Take what was collected and start the next batch empty, so whatever this
        # flush does, emit or raise, the same text is never handled twice
        text, classified, failure = self.target_object_text, self.has_classifications, self._anonymize_error
        self.target_object_text, self.has_classifications, self._anonymize_error = '', False, None
        self._unflushed = False

        # The engine still flushes after writeClassifications raised, and the text
        # then still holds the unredacted input: emit nothing.
        if failure is not None:
            raise RuntimeError('Cannot emit text after failed anonymization') from failure
        if not classified:
            # No classifications received - anonymize with the call's entity types:
            # clean_entity_types drops blank entries and falls back to the common
            # defaults when the result is empty, so detection is never silently disabled
            text = self.IGlobal.recognizer.process(
                text, clean_entity_types(self.settings.entityTypes), **self._redaction()
            )

        # Resume the writeText lane
        self.instance.writeText(text)

    def close(self):
        """Call from engLib, process object startup."""
        # Reset current object context
        self.current_object = None
        self.target_object_path = None
        self.target_object_text = None
