from datetime import date

from rocketlib import IInstanceBase, tool_function
from ai.common.utils import normalize_tool_input


class IInstance(IInstanceBase):
    # The method name is the tool's name. The agent reads description and input_schema
    # to decide when and how to call it, so write them for a model.
    @tool_function(
        description='Count the days between two calendar dates. Use it for any date arithmetic.',
        input_schema={
            'type': 'object',
            'required': ['start', 'end'],
            'properties': {
                'start': {'type': 'string', 'description': 'First date, as YYYY-MM-DD.'},
                'end': {'type': 'string', 'description': 'Second date, as YYYY-MM-DD.'},
            },
        },
    )
    def days_between(self, args):
        args = normalize_tool_input(args, tool_name='days_between')
        # CHANGE: your logic. Return a dict or a string. Report a problem as
        # {'error': '...'} so the agent can read it and try again.
        try:
            days = (date.fromisoformat(str(args.get('end'))) - date.fromisoformat(str(args.get('start')))).days
        except ValueError as e:
            return {'error': f'start and end must be YYYY-MM-DD: {e}'}
        if abs(days) > self.settings.max_days:
            return {'error': f'the span is over {self.settings.max_days} days'}
        return {'days': days, 'weeks': round(days / 7, 1)}
