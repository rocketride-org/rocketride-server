from rocketride import (
    Answer,
    Question,
    QuestionExample,
    QuestionHistory,
    QuestionText,
    QuestionType,
    AnswerError,
    AssistantMessage,
    Message,
    ReasoningBlock,
    StopReason,
    TextBlock,
    Tool,
    ToolCallBlock,
    ToolResultBlock,
    UserMessage,
    DocFilter,
    DocMetadata,
    Doc,
    DocGroup,
)


def answer_error(entry) -> 'AnswerError | None':
    """The failure an ``answers`` entry carries, as ``Answer.fromResult`` reads it, or None."""
    try:
        return Answer.fromResult({'answers': [entry]}).error
    except ValueError:
        # A turn-shaped entry that does not validate is not a failure
        return None


__all__ = [
    'Answer',
    'Question',
    'QuestionExample',
    'QuestionHistory',
    'QuestionText',
    'QuestionType',
    'AnswerError',
    'AssistantMessage',
    'Message',
    'ReasoningBlock',
    'StopReason',
    'TextBlock',
    'Tool',
    'ToolCallBlock',
    'ToolResultBlock',
    'UserMessage',
    'DocFilter',
    'DocMetadata',
    'Doc',
    'DocGroup',
    'answer_error',
]
