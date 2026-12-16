Homes the engagement under a target folder in the sidebar (the folder path is the TARGET NAME, not the asset: Microsoft, Google, GitHub).

**Naming: your name is used.** The path you give is what the sidebar shows; only filesystem-unsafe characters are dropped and empty segments removed. There are no style rules to satisfy - name it the way the operator would say it.

**Good examples:**
- `home(path="/Google")` - one folder, the program's name
- `home(path="/Microsoft/Workspaces")` - a nested folder when the operator's work is a sub-area

**Bad examples (avoid):**
- `home(path="Google")` - no leading slash: refused with a sentence
- `home(path="/Google/">` - malformed path; give a plain `/Segment/Segment` path
