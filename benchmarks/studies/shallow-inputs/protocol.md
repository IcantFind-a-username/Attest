# D-309, R-01 input preparation for ordinary merge-base resolution

The D-304 paired object packs were sufficient for explicit two-revision
replay. D-308 recorded seven missing merge bases. Validate an alternative
input projection without changing either study, rewriting original commits,
overriding the selected base or executing the product again. Use all seven
D-304 development pairs. Check every original merge parent against the
reserved revisions and the seven repair heads. Refuse any conflict.
Use a local transport with no tags, remote, submodules, alternates or lazy
fetching. Limit the copy to the change and its direct parents. Explicitly
audit every object, both source trees, first-parent diff and native Git
merge-base resolution. For merges, sibling-parent trees are consequently
present. These cannot be used for protocols limited to exactly two commits.
Keep unknown and refused inputs. Never expose a future revision. No product
claim, no labels, no amendments to previous answers.

The first diagnostic stopped at the second input. Its merge base and all
objects matched, but the automatic abbreviated blob ID length differed
across the two object populations. Prohibit abbreviations in both diffs,
require complete binary patch equality, retain the first copies and validate
the full set into a new location. No detector attempts in either projection.
