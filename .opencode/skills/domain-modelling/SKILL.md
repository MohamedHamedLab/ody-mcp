---
name: domain-modelling
description: Model business concepts, relationships, lifecycles and invariants
  using owner language and concrete scenarios.
---

# Domain Modelling

Use this skill when a requirement or design depends on what a business concept
means, who controls it, how it relates to other concepts, or when it can change.
Keep the model as small as the current decision allows.

## Establish the domain

1. Start with the owner’s wording, confirmed requirements and relevant examples.
   Retrieve existing glossary terms, behaviours or decisions when they could
   change the model. Record the source of each material rule.
2. List the concepts and actors that explain the examples. For each concept,
   capture its business meaning, distinguishing attributes, and identity or
   value semantics when that difference matters. Clarify overloaded terms with
   the owner.
3. Describe the relationships using business verbs. Record ownership, optionality
   and cardinality where they affect a rule or outcome. Mark each unresolved
   relationship or rule as a question or hypothesis.

## Test the model

4. For concepts that change over time, identify the relevant states, triggering
   events, actors who can initiate a transition, and rules that hold before and
   after it. Include rejection, cancellation or missing information where those
   scenarios affect the intended behaviour.
5. Walk through a typical example and a boundary case. Check whether the model
   explains each result and preserves the owner’s constraints. Use counterexamples
   to expose ambiguity and test any proposed invariant.
6. Return the agreed vocabulary, material relationships, states and rules with
   examples. Distinguish owner decisions, inferences and unresolved alternatives.
   Return product choices to the owner before using them as design constraints.

A short glossary and examples can be sufficient. Add a diagram when relationships
or state transitions are easier to inspect visually. Keep storage and implementation
choices in architecture evaluation.

Durable behaviors and decisions that encode the model are recorded through
engineering-proposals; this skill keeps the model, not the record.
