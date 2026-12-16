Starts a new engagement: a full hunt in its own session. Only when the operator explicitly asked for an engagement, a hunt, or a target to be tested.

**Naming: your name is used.** The session is named from what you write - the title you give is the name the sidebar shows, kept verbatim apart from mechanical safety (unsafe characters, a length cap). Say the whole thing in the mission; don't compress it into a code name.

**Good examples:**
- `start_engagement(mission="Test example.com's login and session handling for auth bypasses.", target="example.com")` - a full, human sentence
- `start_engagement(mission="Hunt the public API surface of the Example program for IDOR.", target="Example program", mode="bbp")` - names the program and the mode it asked for

**Bad examples (avoid):**
- `start_engagement(mission="test")` - too thin: no agent can work from it
- `start_engagement(mission="...", mode="maximum")` - inventing a mode/permissions the operator did not ask for
