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
NER Recognizer using HuggingFace transformers via model server.

This module provides named entity recognition capabilities using the
RocketRide model server's transformers pipeline support.
"""

from typing import Any, Dict, List, Mapping

from rocketlib import debug, error

from ai.common.models.transformers import pipeline


class NERRecognizer:
    """
    Named Entity Recognition using transformers pipeline.

    This class wraps a HuggingFace NER pipeline and provides entity
    extraction with confidence thresholding and result formatting.
    """

    def __init__(self, config: Mapping[str, Any]):
        """
        Initialize NER recognizer.

        The confidence threshold and the metadata switch are each call's:
        ``extract_entities`` takes the threshold, the instance reads the switch.

        Args:
            config: The control's resolved configuration (model, aggregation_strategy:
                both shape the loaded pipeline); defaults are the schema's.
        """
        self.model_name = config['model']
        self.aggregation_strategy = config['aggregation_strategy']

        # Initialize the NER pipeline
        # The pipeline will automatically use the model server if available,
        # or fall back to local execution
        self.ner_pipeline = pipeline(task='ner', model=self.model_name, aggregation_strategy=self.aggregation_strategy)

        debug(f'ner: initialized with model {self.model_name}, aggregation {self.aggregation_strategy}')

    def extract_entities(self, text: str, min_confidence: float) -> List[Dict[str, Any]]:
        """
        Extract named entities from text.

        Args:
            text: Input text to process
            min_confidence: The call's threshold: entities scoring below it are dropped

        Returns:
            List of entity dictionaries with keys:
                - entity_group: Entity type (PER, ORG, LOC, etc.)
                - word: The entity text
                - score: Confidence score
                - start: Start position in text
                - end: End position in text

        Raises:
            Exception: The model call's own error, logged and re-raised.
        """
        if not text or not text.strip():
            return []

        try:
            # Run NER pipeline
            # The pipeline automatically handles:
            # - Tokenization
            # - Model inference
            # - Post-processing
            # Submit a single-item list: PipelineProxy forwards the inputs to the
            # model server unchanged, so a bare string would let the server
            # derive a batch size from the text length instead of 1.
            results = self.ner_pipeline([text])
            # RocketRide's local and remote wrappers return one result envelope
            # per input. This call submits a single text, whose complete HF
            # entity dictionaries are carried in the 'entities' field.
            raw_entities = []
            if results:
                raw_entities = results[0]['entities']

            # Filter by confidence threshold
            filtered_entities = [entity for entity in raw_entities if entity.get('score', 0) >= min_confidence]

            # Format results
            formatted_entities = []
            for entity in filtered_entities:
                formatted_entities.append(
                    {
                        'entity_group': entity.get('entity_group', entity.get('entity', 'UNKNOWN')),
                        'word': entity.get('word', ''),
                        'score': entity.get('score', 0.0),
                        'start': entity.get('start', 0),
                        'end': entity.get('end', 0),
                    }
                )

            return formatted_entities

        except Exception as e:
            # A failed model call is not a text with no entities: the object fails
            error(f'ner: error extracting entities: {e}')
            raise

    def get_entity_summary(self, entities: List[Dict[str, Any]]) -> Dict[str, List[str]]:
        """
        Get a summary of entities grouped by type.

        Args:
            entities: List of entity dictionaries

        Returns:
            Dictionary mapping entity types to lists of unique entity texts
        """
        summary = {}

        for entity in entities:
            entity_type = entity['entity_group']
            entity_text = entity['word']

            if entity_type not in summary:
                summary[entity_type] = []

            if entity_text not in summary[entity_type]:
                summary[entity_type].append(entity_text)

        # Sort each list
        for entity_type in summary:
            summary[entity_type].sort()

        return summary

    def format_entities_for_display(self, entities: List[Dict[str, Any]]) -> str:
        """
        Format entities as human-readable text.

        Args:
            entities: List of entity dictionaries

        Returns:
            Formatted string representation
        """
        if not entities:
            return 'No entities found.'

        summary = self.get_entity_summary(entities)

        lines = [f'Found {len(entities)} entities:']

        # Map entity types to readable names
        type_names = {
            'PER': 'People',
            'PERSON': 'People',
            'ORG': 'Organizations',
            'LOC': 'Locations',
            'LOCATION': 'Locations',
            'MISC': 'Miscellaneous',
            'DATE': 'Dates',
            'TIME': 'Times',
            'MONEY': 'Monetary Values',
            'PERCENT': 'Percentages',
        }

        for entity_type, words in summary.items():
            readable_type = type_names.get(entity_type.upper(), entity_type)
            lines.append(f'\n{readable_type} ({len(words)}):')
            for word in words:
                lines.append(f'  - {word}')

        return '\n'.join(lines)
