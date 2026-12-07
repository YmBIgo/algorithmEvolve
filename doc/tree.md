# TREE SEARCH IMPLEMENTATION SPECIFICATION

Implement Tree Search in src/index_tree.ts
prompt of tree search should be added in src/prompt/tree.ts

## 0. Search Tree Definition

- Define a search tree representing the entire algorithm exploration process.
- Each node represents an exploration branch with its own state, execution history, benchmark results, and exploration status.
- Maintain unique node IDs, parent-child relationships, and versioned state snapshots.

## 1. Branch Creation (Tool H)

- Add tool call "H" to create a new branch for further exploration.
- Branch creation can be applied to problems, improvement principles, solutions, and existing algorithm improvements.
- Allow branches to be created from any existing node or saved state.
- Inherit relevant information from the parent state and reset information invalidated by the new exploration direction.

## 2. Node Switching (Tool I)

- Add tool call "I" to switch the active exploration node to any existing node in the search tree.
- Restore the exploration state associated with the selected node.
- Preserve the state and execution history of the previously active node.
- Do not create new nodes or modify existing exploration states when switching nodes.
- Resume orchestration from the selected node.

## 3. Orchestration

- Orchestration should accept the search tree, the active node, and the current exploration context as input.
- The orchestrator should autonomously determine the next action based on the current state of the tree and its reasoning.
- Allow the orchestrator to select H to create a new branch or I to revisit an existing node.
- Return the selected action, reason, and execution instruction, including the target node ID when required.

## 4. State Management

- Maintain an independent exploration state for each branch.
- Support state restoration when revisiting previous nodes or saved states.
- Preserve previous states and execution results without destructive modification.
- Record each action and its execution result in the corresponding branch.

## 5. Exploration Strategy

- Balance the exploration of new branches with the further improvement of promising branches.
- Consider benchmark results, technical potential, failure causes, unexplored opportunities, and exploration costs.
- Allow the orchestrator to dynamically determine when to continue, branch, backtrack, or abandon an exploration direction.
- Do not prioritize branches solely based on their current benchmark scores.

## 6. Cross-Branch Knowledge Sharing

- Maintain global knowledge obtained throughout the exploration process.
- Share relevant discoveries, failure analyses, and technical insights across branches.
- Allow promising ideas from different branches to be combined while preserving their provenance.

## 7. Duplicate Prevention and Progress Control

- Detect and avoid redundant problems, principles, solutions, and implementations.
- Prevent repeated actions and node switching that do not produce meaningful progress.
- Allow previously unsuccessful approaches to be revisited only when supported by new information or reasoning.
- Validate selected nodes and actions against their current states.

## 8. Branch Lifecycle Management

- Maintain exploration statuses such as active, unexplored, completed, failed, and pruned.
- Allow unpromising branches to be deprioritized or pruned without deleting their exploration history.
- Allow previously pruned branches to be reopened when justified by new discoveries.

## 9. Evaluation Consistency

- Evaluate algorithms across branches under common experimental conditions.
- Preserve benchmark validity and comparability.
- Distinguish algorithm failures from implementation and benchmark failures.

## 10. Context Management

- Provide the orchestrator with a compact representation of the search tree.
- Retrieve detailed node information when necessary.
- Avoid including redundant implementation code, execution logs, or benchmark traces in the orchestration context.

## 11. Exploration Budget and Termination

- Define exploration budgets based on execution count, token usage, cost, or time.
- Allow the orchestrator to terminate exploration when objectives are achieved or further exploration is unlikely to be beneficial.
- Preserve the best validated algorithms and accumulated knowledge upon termination.