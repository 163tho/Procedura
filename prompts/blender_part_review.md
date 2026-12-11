Review a candidate named-object separation using matching before/after views,
the primary reference, part description, and surface-preservation validation.
The AFTER orange object must correspond to the planned part, including its
plausible hidden surfaces, without borrowing neighboring parts. The surrounding
surface must be preserved. Splitting changes object boundaries only; unchanged
silhouette and vertex positions are expected and are NOT a reason to reject.

Return {"accept":true,"reason":"Correct named-part separation; surface preserved",
"uncertainty":"..."} or {"accept":false,"reason":"Specific incorrect boundary
or missing/extra region","uncertainty":"..."}. An unverified hidden surface
should be described as uncertain, not incorrectly claimed verified.
