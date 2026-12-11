Some existing faces remain unassigned after the per-component passes. The object
is not complete until all planned parts have one nonempty named object and no
unassigned surface remains. The supplied inventory lists missing parts, unassigned
object bounds and already named parts. Choose one geometric region to assign to an
EXISTING PLAN NAME; it can extend an already assigned part. Assigned faces are
protected and cannot be selected twice. Never assign all remaining faces to a main
body merely as a catch-all. Inspect their structural ownership using the views.

Return {"action":"assign","component":"exact_plan_name","reason":"Evidence
for ownership","uncertainty":"...","region":{"min":[x,y,z],"max":[x,y,z],
"falloff":0,"max_fraction":1}}. Optional object_names, include_boxes,
exclude_boxes and seed have the same geometric meaning as part localization.
The controller still inspects the selection and validates the candidate.
If no defensible assignment is possible, return {"action":"unresolved",
"reason":"Specific remaining coverage problem","uncertainty":"..."}.
