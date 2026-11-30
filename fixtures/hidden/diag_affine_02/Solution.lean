-- lean_status: unchecked (no toolchain in stage fixture_fake_clock; reference proof, hidden from routers)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_affine_02 (n x : ℕ) :
    ((fun y : ℕ => y + 18)^[n] x) % 6 = x % 6 := by
  -- @step:inv_intro
  have hstep : ∀ y : ℕ, (fun y : ℕ => y % 6) ((fun y : ℕ => y + 18) y) = (fun y : ℕ => y % 6) y := by
    -- @step:inv_step
    intro y; dsimp only; omega
  -- @step:inv_conclude
  exact RsiLean.inv_iterate (fun y : ℕ => y + 18) (fun y : ℕ => y % 6) hstep n x

end RsiLean.Fixture
