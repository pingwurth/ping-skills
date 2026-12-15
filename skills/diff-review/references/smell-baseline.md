# Fowler Code Smell Baseline (12 Heuristics)

Applied alongside documented repo standards (`CLAUDE.md`, `AGENTS.md`, `CODING_STANDARDS.md`) in `diff-review` (`medium` / `high` / `xhigh` / `max`).

## Governing Rules

1. **Repo standards override.** Where a documented project rule endorses a pattern, suppress the smell.
2. **Skip tooling territory.** Do not flag anything linters, compilers, or static checks already enforce.
3. **Judgement calls only.** Label each finding `"possible <Smell>"` with severity `nit`; correctness bugs and hard standard breaches always outrank baseline smells when the output cap cuts.

## Smells (*what it is* → *how to fix*)

- **Mysterious Name**: identifier hides what it does or holds → rename honestly; if no clear name fits, the design is murky.
- **Duplicated Code**: same logic shape repeats across hunks or files in the diff → extract the shared helper and call it from both sites.
- **Feature Envy**: method reaches into another object's data more than its own → move the logic onto the data it envies.
- **Data Clumps**: the same few fields or parameters keep traveling together → bundle into one dedicated type/record.
- **Primitive Obsession**: raw string/int stands in for a domain concept with invariants → wrap in a small value type or enum.
- **Repeated Switches**: identical `switch`/`if`-cascade on the same discriminator repeats across the change → replace with polymorphism or a shared dispatch map.
- **Shotgun Surgery**: one logical change forces scattered edits across many unrelated files → colocate what changes together.
- **Divergent Change**: one file/class is edited for several unrelated reasons → split along axis of change.
- **Speculative Generality**: abstractions, flags, or hooks unused by this change → delete and inline until a real caller arrives.
- **Message Chains**: long `a.b().c().d()` navigation exposing internal structure → hide the walk behind a method on the nearest owner.
- **Middle Man**: class/function that mostly delegates onward without adding semantics → remove indirection and call the target directly.
- **Refused Bequest**: subclass ignores or overrides most inherited behavior → replace inheritance with composition.
