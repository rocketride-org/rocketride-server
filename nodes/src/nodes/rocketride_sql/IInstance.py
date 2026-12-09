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

"""RocketRide SQL instance: the database node's tools and lanes, served through the database door."""

from rocketlib import tool_function

from ai.common.database import DatabaseInstanceBase, SqlSession
from ai.common.database.db_instance_base import BEGIN_MODE_PROPERTIES
from ai.common.database.door_session import DoorSqlSession
from ai.common.door_scope_words import door_scope_word

from .IGlobal import IGlobal

#: What the dialect tool answers for each dialect the door reaches; ``postgres`` is what the node always said
_DIALECT_NAMES = {'postgresql': 'postgres', 'sqlite': 'sqlite'}


class IInstance(DatabaseInstanceBase):
    """RocketRide SQL instance.

    Every tool (``get_data``, ``get_schema``, ``get_sql``, ``execute``, ``begin``, ``commit``, ``rollback``,
    ``dialect``, ``refresh_schema``) and every lane (questions, table, answers, with auto-created tables) is
    ``DatabaseInstanceBase``'s. The one difference is where the statements run: this pipe's session is the database
    door scoped as the node's ``scope`` setting says (``@me``, ``@team``, ``@org`` or ``@<team name>``; an old
    pipe's empty scope is rewritten to ``@org`` by the pipe conversion), one per instance, and the server decides
    which database that scope is for the run.
    """

    IGlobal: IGlobal

    def _db_display_name(self) -> str:
        """Return the name the tool descriptions use."""
        return 'RocketRide SQL'

    def _beginTakesModes(self) -> bool:
        """Return True: begin's ``isolation``, ``readOnly`` and ``deferrable`` go to the door's opening."""
        return True

    @tool_function(
        input_schema={'type': 'object', 'properties': dict(BEGIN_MODE_PROPERTIES)},
        output_schema=DatabaseInstanceBase.begin.__tool_meta__['output_schema'],
        description=DatabaseInstanceBase.begin.__tool_meta__['description'],
    )
    def begin(self, args):
        """Begin a transaction on this pipe in the modes the call names (``DatabaseInstanceBase.begin``).

        Args:
            args: The tool input: ``isolation``, ``readOnly`` and ``deferrable``, each optional.

        Returns:
            ``{ok, nodeId}``, as the base answers.
        """
        return super().begin(args)

    def _db_dialect(self) -> str:
        """Return the dialect of the database the door reaches: ``postgres``, or ``sqlite`` on OSS without a broker.

        The door is asked, so this reaches the server, and a scope the run cannot reach is refused here as at any
        other call; the node no longer assumes PostgreSQL, which a self-hosted server without a broker is not.

        Raises:
            DoorRefusalError: The server refused the scope; the message is its sentence.
        """
        dialect = self._sqlSession().dialect()
        return _DIALECT_NAMES.get(dialect, dialect)

    def _databaseFieldNote(self) -> str:
        """Say that the schema tools' ``database`` field is the scope word: the node never learns the name.

        Returns:
            The sentence the get_schema and refresh_schema descriptions end with.
        """
        return (
            ' The database field is the scope this node reaches (@org, @team, @me or @<team name>), not a '
            'database name: the server picks the database for each run and never tells the node its name.'
        )

    def _openSqlSession(self) -> SqlSession:
        """Make this pipe's session on the database door, scoped by the node's configuration.

        Returns:
            The session; nothing is sent until its first call.

        Raises:
            DoorError: The ``scope`` setting is no scope word the door accepts; nothing is sent.
        """
        # The configuration's scope; the schema's default is @org, the database every older pipe used, and an
        # empty one is read the same (door_scope_word): an empty word to the door would be the caller's own database
        scope = door_scope_word(self.IGlobal.config['scope'])
        return DoorSqlSession(self.database.scope(scope), name=scope)
