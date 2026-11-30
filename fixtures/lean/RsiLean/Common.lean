-- lean_status: unchecked (no toolchain in stage fixture_fake_clock)
import Mathlib

namespace RsiLean

/-- A quantity preserved by one step of `f` is preserved along all iterates. -/
theorem inv_iterate {α β : Type*} (f : α → α) (q : α → β)
    (h : ∀ y, q (f y) = q y) : ∀ n x, q (f^[n] x) = q x := by
  intro n
  induction n with
  | zero => intro x; rfl
  | succ k ih =>
    intro x
    exact (ih (f x)).trans (h x)

end RsiLean
