-- lean_status: unchecked (no toolchain in stage fixture_fake_clock; reference proof, hidden from routers)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_piles_01 (n : ℕ) :
    ((fun p : ℤ × ℤ => (p.1 + 4, p.2 - 4))^[n] (2, 3)).1 +
      ((fun p : ℤ × ℤ => (p.1 + 4, p.2 - 4))^[n] (2, 3)).2 = (2 : ℤ) + 3 := by
  -- @step:inv_intro
  have hstep : ∀ y : ℤ × ℤ, (fun p : ℤ × ℤ => p.1 + p.2) ((fun p : ℤ × ℤ => (p.1 + 4, p.2 - 4)) y) = (fun p : ℤ × ℤ => p.1 + p.2) y := by
    -- @step:inv_step
    intro y; dsimp only; ring
  -- @step:inv_conclude
  exact RsiLean.inv_iterate (fun p : ℤ × ℤ => (p.1 + 4, p.2 - 4)) (fun p : ℤ × ℤ => p.1 + p.2) hstep n (2, 3)

end RsiLean.Fixture
