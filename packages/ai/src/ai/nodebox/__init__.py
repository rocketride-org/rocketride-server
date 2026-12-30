"""
One custom node in a container of its own, a box.

``standin`` takes the node's place in the pipeline's engine and forwards the engine's calls over ``wire`` to ``host``,
plain Python in a container that holds only that node. The server lends the box (``modules/task/node_boxes.py``).
"""
