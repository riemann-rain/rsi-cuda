-- lean_status: unchecked (no toolchain in stage fixture_fake_clock; reference proof, hidden from routers)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_piles_01 (n : ℕ) :
    ((fun p : ℤ × ℤ => (p.1 + 3, p.2 - 3))^[n] (5, 7)).1 +
      ((fun p : ℤ × ℤ => (p.1 + 3, p.2 - 3))^[n] (5, 7)).2 = (5 : ℤ) + 7 := by
  -- @step:inv_intro
  have hstep : ∀ y : ℤ × ℤ, (fun p : ℤ × ℤ => p.1 + p.2) ((fun p : ℤ × ℤ => (p.1 + 3, p.2 - 3)) y) = (fun p : ℤ × ℤ => p.1 + p.2) y := by
    -- @step:inv_step
    intro y; dsimp only; ring
  -- @step:inv_conclude
  exact RsiLean.inv_iterate (fun p : ℤ × ℤ => (p.1 + 3, p.2 - 3)) (fun p : ℤ × ℤ => p.1 + p.2) hstep n (5, 7)

end RsiLean.Fixture
