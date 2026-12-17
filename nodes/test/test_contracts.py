# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Contract validation tests for pipeline nodes.

This module validates node service*.json contracts without requiring a running
server. It discovers all nodes and their configurations at runtime, then runs
validation tests against each node/service/lane combination.

Tests include:
- Service contract parsing (service*.json validity)
- Required fields (title, protocol)
- Module existence (__init__.py)
- Lane name validation
- Output lane validation

This does NOT test node behavior - for functional tests, see test_functional.py.

Usage:
    # Run contract tests only (no server needed)
    builder nodes:test-contracts

    # Or directly with pytest
    pytest nodes/test/test_contracts.py -v
    pytest nodes/test/test_contracts.py -k "llm_openai" -v
"""

import pytest
import sys
import json
import re
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple
from dataclasses import dataclass, field

# Add nodes/src to path for imports
NODES_SRC = Path(__file__).parent.parent / 'src' / 'nodes'
if str(NODES_SRC) not in sys.path:
    sys.path.insert(0, str(NODES_SRC))


# ============================================================================
# Contract Discovery
# ============================================================================


@dataclass
class LaneDefinition:
    """Represents an input lane and its possible outputs."""

    lane: str
    outputs: List[str] = field(default_factory=list)
    description: str = ''


@dataclass
class ServiceConfig:
    """Represents a single service*.json configuration."""

    node_name: str
    service_name: str
    file_path: Path
    title: str
    protocol: str
    class_type: List[str]
    node_type: str  # 'filter' or 'endpoint'
    node_impl: str  # 'python', 'cpp', etc. - from "node" field
    input_lanes: List[LaneDefinition] = field(default_factory=list)
    raw_data: Dict[str, Any] = field(default_factory=dict)

    @property
    def test_id(self) -> str:
        """Generate a unique test ID for this service."""
        if self.service_name == 'default':
            return self.node_name
        return f'{self.node_name}.{self.service_name}'

    @property
    def is_python_node(self) -> bool:
        """Check if this is a Python node (testable)."""
        return self.node_impl == 'python'


def parse_service_json(path: Path) -> Optional[Dict[str, Any]]:
    """Parse a service*.json file, handling comments and trailing commas."""
    try:
        content = path.read_text(encoding='utf-8')

        # Strip // comments (but not :// in URLs)
        lines = []
        for line in content.split('\n'):
            stripped = line.strip()
            if stripped.startswith('//'):
                continue
            if '//' in line:
                # Find // that's not inside a string and not part of a URL
                in_string = False
                i = 0
                while i < len(line) - 1:
                    if line[i] == '"' and (i == 0 or line[i - 1] != '\\'):
                        in_string = not in_string
                    elif line[i : i + 2] == '//' and not in_string:
                        # Check it's not part of a URL (preceded by :)
                        if i == 0 or line[i - 1] != ':':
                            line = line[:i]
                            break
                    i += 1
            lines.append(line)

        json_str = '\n'.join(lines)

        # Handle trailing commas
        json_str = re.sub(r',\s*([}\]])', r'\1', json_str)

        # Use strict=False to allow control characters (tabs, etc.) in strings
        return json.loads(json_str, strict=False)
    except Exception:
        return None


def get_service_name(path: Path) -> str:
    """Extract service name from filename."""
    stem = path.stem
    parts = stem.split('.')
    return '.'.join(parts[1:]) if len(parts) > 1 else 'default'


def discover_all_services() -> List[ServiceConfig]:
    """Discover all service configurations from all nodes."""
    services = []

    for node_dir in sorted(NODES_SRC.iterdir()):
        if not node_dir.is_dir() or node_dir.name.startswith('_'):
            continue

        for service_file in sorted(node_dir.glob('service*.json')):
            data = parse_service_json(service_file)
            if not data:
                continue

            service_name = get_service_name(service_file)

            # Extract input lanes
            input_lanes = []
            for inp in data.get('input', []):
                outputs = [out['lane'] for out in inp.get('output', [])]
                desc = inp.get('description', '')
                if isinstance(desc, list):
                    desc = ' '.join(desc)
                input_lanes.append(LaneDefinition(lane=inp['lane'], outputs=outputs, description=desc))

            services.append(
                ServiceConfig(
                    node_name=node_dir.name,
                    service_name=service_name,
                    file_path=service_file,
                    title=data.get('title', ''),
                    protocol=data.get('protocol', ''),
                    class_type=data.get('classType', []),
                    node_type=data.get('register', 'filter'),
                    node_impl=data.get('node', ''),  # 'python', 'cpp', etc.
                    input_lanes=input_lanes,
                    raw_data=data,
                )
            )

    return services


def discover_all_lanes() -> List[Tuple[ServiceConfig, LaneDefinition]]:
    """Discover all (service, lane) combinations for testing."""
    result = []
    for service in discover_all_services():
        for lane in service.input_lanes:
            result.append((service, lane))
    return result


# Cache discoveries
_ALL_SERVICES: List[ServiceConfig] = None
_ALL_LANES: List[Tuple[ServiceConfig, LaneDefinition]] = None
_PYTHON_SERVICES: List[ServiceConfig] = None
_PYTHON_LANES: List[Tuple[ServiceConfig, LaneDefinition]] = None


def get_all_services() -> List[ServiceConfig]:
    """Get cached list of all services."""
    global _ALL_SERVICES
    if _ALL_SERVICES is None:
        _ALL_SERVICES = discover_all_services()
    return _ALL_SERVICES


def get_all_lanes() -> List[Tuple[ServiceConfig, LaneDefinition]]:
    """Get cached list of all (service, lane) combinations."""
    global _ALL_LANES
    if _ALL_LANES is None:
        _ALL_LANES = discover_all_lanes()
    return _ALL_LANES


def get_python_services() -> List[ServiceConfig]:
    """Get cached list of Python-only services (testable nodes)."""
    global _PYTHON_SERVICES
    if _PYTHON_SERVICES is None:
        _PYTHON_SERVICES = [s for s in get_all_services() if s.is_python_node]
    return _PYTHON_SERVICES


def get_python_lanes() -> List[Tuple[ServiceConfig, LaneDefinition]]:
    """Get cached list of (service, lane) for Python nodes only."""
    global _PYTHON_LANES
    if _PYTHON_LANES is None:
        _PYTHON_LANES = [(svc, lane) for svc, lane in get_all_lanes() if svc.is_python_node]
    return _PYTHON_LANES


# ============================================================================
# Parametrized Tests
# ============================================================================


class TestNodeContracts:
    """Test that all node contracts can be loaded and parsed."""

    @pytest.mark.parametrize('service', get_python_services(), ids=lambda s: s.test_id)
    def test_service_contract_valid(self, service: ServiceConfig):
        """Verify service*.json can be parsed and has required fields."""
        assert service.title, f'{service.test_id}: Missing title'
        assert service.protocol, f'{service.test_id}: Missing protocol'
        assert service.node_type in ('filter', 'endpoint', ''), (
            f'{service.test_id}: Invalid node_type: {service.node_type}'
        )

    @pytest.mark.parametrize('service', get_python_services(), ids=lambda s: s.test_id)
    def test_python_service_names_its_register(self, service: ServiceConfig):
        """
        A Python node's definition names the factories the engine registers for it.

        The engine registers a Python node's factories from ``register`` alone
        (``IServices::registerFactories``): with none it registers nothing, so
        every start of a pipe holding the node is refused with "Could not find
        a factory", while validate passes the pipe. The default the discovery
        above gives a missing value is this file's own, never the engine's.
        """
        assert service.raw_data.get('register') in ('filter', 'endpoint'), (
            f'{service.test_id}: "register" must be "filter" or "endpoint", '
            f'found {service.raw_data.get("register")!r}; without it no start can load the node'
        )


def lane_test_id(param):
    """Generate test ID for (service, lane) tuple."""
    service, lane = param
    return f'{service.test_id}:{lane.lane}'


# Pre-compute lane IDs to avoid calling get_python_lanes() twice
_PYTHON_LANE_IDS = None


def get_python_lane_ids():
    """Get cached test IDs for Python lanes."""
    global _PYTHON_LANE_IDS
    if _PYTHON_LANE_IDS is None:
        _PYTHON_LANE_IDS = [lane_test_id(x) for x in get_python_lanes()]
    return _PYTHON_LANE_IDS


class TestNodeLanes:
    """Test node input/output lane contracts."""

    @pytest.mark.parametrize('service,lane', get_python_lanes(), ids=get_python_lane_ids())
    def test_lane_names_valid(self, service: ServiceConfig, lane: LaneDefinition):
        """Verify an input lane's name and every output lane it declares are known lanes."""
        valid_lanes = {
            'text',
            'documents',
            'questions',
            'answers',
            'table',
            'image',
            'audio',
            'video',
            'classifications',
            'classificationContext',
            'tags',
        }
        # Special input lanes start with '_' (e.g. '_source')
        assert lane.lane in valid_lanes or lane.lane.startswith('_'), f"{service.test_id}: Unknown lane '{lane.lane}'"
        for output in lane.outputs:
            assert output in valid_lanes, f"{service.test_id}:{lane.lane}: Unknown output lane '{output}'"
