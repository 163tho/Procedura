Localize the planned component in the CURRENT existing mesh so it can be separated
into a named Blender object. This step is REQUIRED even if no shape correction is
needed. "Looks like the reference" is not a reason to skip part assignment.
The original planning stage is unchanged. You are labeling and splitting existing
surface geometry; do not rebuild, duplicate, delete or invent geometry.

Use the supplied object bounds, coordinate frame and five world views (including
top and reverse-side views). Previously assigned objects are protected and excluded
from this selection automatically. You can select only unassigned faces.
Return {"action":"select","reason":"Why this isolates the component",
"uncertainty":"Remaining label ambiguity", "region":{"min":[x,y,z],"max":[x,y,z],
"falloff":0,"max_fraction":1,"object_names":["source_mesh_name"]}}.

object_names is optional; use it when an existing object isolates the part. min/max
are always world bounds. For a complex part, optionally add include_boxes (union)
and exclude_boxes, each an array of {"min":[x,y,z],"max":[x,y,z]}. An optional seed
follows connectivity only within the spatial selection. Partitioning selects faces
whose vertices ALL satisfy the selector; the orange overlay shows the exact faces.
max_fraction may be 1 for separation because moving faces between objects preserves
the surface. This does not permit global shape edits. No falloff for partitioning.

Use conservative geometric boundaries for fused geometry. Include plausible hidden
surfaces belonging to this part without claiming their appearance is verified.
Never equate a loose connected island with a semantic part without inspecting it.
The controller will render your selection and require confirmation before splitting.
If localization is still ambiguous after inspection, return
{"action":"unresolved","reason":"Specific obstacle","uncertainty":"..."}.
This records an incomplete part; it cannot count as successful final output.
