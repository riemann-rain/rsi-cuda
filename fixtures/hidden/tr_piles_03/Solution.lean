-- lean_status: unchecked (no toolchain in stage fixture_fake_clock; reference proof, hidden from routers)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_piles_03 (n : ℕ) :
    ((fun p : ℤ × ℤ => (p.1 + 5, p.2 - 5))^[n] (1, 1)).1 +
      ((fun p : ℤ × ℤ => (p.1 + 5, p.2 - 5))^[n] (1, 1)).2 = (1 : ℤ) + 1 := by
  -- @step:inv_intro
  have hstep : ∀ y : ℤ × ℤ, (fun p : ℤ × ℤ => p.1 + p.2) ((fun p : ℤ × ℤ => (p.1 + 5, p.2 - 5)) y) = (fun p : ℤ × ℤ => p.1 + p.2) y := by
    -- @step:inv_step
    intro y; dsimp only; ring
  -- @step:inv_conclude
  exact RsiLean.inv_iterate (fun p : ℤ × ℤ => (p.1 + 5, p.2 - 5)) (fun p : ℤ × ℤ => p.1 + p.2) hstep n (1, 1)

end RsiLean.Fixture
