-- lean_status: unchecked (no toolchain in stage fixture_fake_clock; reference proof, hidden from routers)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_piles_02 (n : ℕ) :
    ((fun p : ℤ × ℤ => (p.1 + 6, p.2 - 6))^[n] (10, 1)).1 +
      ((fun p : ℤ × ℤ => (p.1 + 6, p.2 - 6))^[n] (10, 1)).2 = (10 : ℤ) + 1 := by
  -- @step:inv_intro
  have hstep : ∀ y : ℤ × ℤ, (fun p : ℤ × ℤ => p.1 + p.2) ((fun p : ℤ × ℤ => (p.1 + 6, p.2 - 6)) y) = (fun p : ℤ × ℤ => p.1 + p.2) y := by
    -- @step:inv_step
    intro y; dsimp only; ring
  -- @step:inv_conclude
  exact RsiLean.inv_iterate (fun p : ℤ × ℤ => (p.1 + 6, p.2 - 6)) (fun p : ℤ × ℤ => p.1 + p.2) hstep n (10, 1)

end RsiLean.Fixture
