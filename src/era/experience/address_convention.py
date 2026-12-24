"""Use the same functional coordinates for publishing and requesting experience."""

ADDRESS_CONVENTION = """
Set goal to a short English imperative verb and the stable object type. Set relation to a short
English role relationship. Omit articles and instance-specific values in both labels.
When the sole purpose is to answer one factual question, use "identify" followed by the precise
requested attribute or participant type. Use the same convention when indexing a fact that answers
that question, even when the statement is declarative. Relate the subject type to the requested
attribute or participant type in that direction, using "to". Never replace the target with a broad
topic or the act of reporting it. Preserve qualifiers that change which fact is requested.
This convention never converts verification, calculation, action, or a request for evidence into a fact.
When the operation is the same across editions or stages of one object, use its unqualified
type in goal. Bind the actual edition to the action in the source, not to the goal label.
Keep distinctions that change the operation or object type. Never discard an applicable
restriction, prerequisite, recipient role or required method when generalizing the goal.
Use the requested end result as the main object, not the intermediate operations used to produce it.
When several steps produce one deliverable, use its creation as the goal ("prepare" + object type)
and relation "inputs to result" for a simple transformation with no other required role.
A calculation whose only output is the computed quantity is always addressed as
"calculate" + precise quantity type, relation "inputs to result". This takes priority over
the creation rule above even when recording the value in a form, note or other container.
Checking the inputs or result as part of this calculation is intrinsic to the procedure.
Use the full conventional mathematical name of the quantity even when the request uses
ordinary shorthand. Distinguish variants that change the calculation. For example, the
ordinary unweighted average is the arithmetic mean, distinct from a weighted or geometric
mean. Use no input type, application domain or units in the operation label.
When the requested deliverable is a reusable function, use "prepare function" and
"inputs to result" even if the function computes a quantity. Apply this also when
indexing a function implementation. Testing that function on sample data is part of
the same action unless a separate report or other independent output is requested.
Use the fragment requesting the function as the main action even if a later fragment
supplies test cases. Keep explicit implementation language and mandatory tools as
constraints. Never infer a required tool from an example.
For a calculation alone, checking the computed value without a specified method or
separate report is intrinsic, even if explicitly requested. It is still required.
A rule selecting which inputs participate (such as excluding missing values) is a
binding restriction. On both publication and lookup, copy that rule verbatim into
constraints, including its verb and qualifiers. Distinguish it from a statement of
what data happens to be present. Retain any actual prerequisites separately.
Keep independent outputs, required methods, deadlines and qualifications in their own fields.
Preserve specific relationships where direction, participants or their roles matter.
For a single affirmative, unqualified output serialization requirement, use one ordinary
constraint consisting of the exact format name alone. Omit the command verb, preposition
and generic words for output or format. This specific convention overrides the general
phrase boundary rule. A serialization format is not a delivery channel, another result,
or a role in relation. Preserve the full restriction for prohibitions, conditions,
exceptions and qualified requirements. Do not select one of several open alternatives.
Keep input properties and applicability thresholds separate from output methods.
They remain facts or prerequisites to verify, never proof that a requirement is met.
On both publication and reading, distinguish the requested operation from the implementation.
For a named, versioned specification preserve the exact mandatory method clause of the work order
as a constraint. Implementation details that only the author describes remain in the body and
must not become extra requirements for the reader to already know the answer. Preserve any
additional mandatory method, scope, exception or output requested by the caller. Retain all
runtime prerequisites separately, including tool availability, specification identity and actual
input limits when relevant. An observed example is not a permanent condition on future input.
For the identity of a requested specification use source.specification.id, for an actual list
length use input.length, for actual extrema use input.minimum and input.maximum. Use
input.integer_list for the requirement of an integral list and tool.<name>.available for
actual availability. Never infer any of those values from a proposed procedure or its example.
"""
