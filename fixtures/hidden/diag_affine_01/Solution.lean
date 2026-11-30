-- lean_status: unchecked (no toolchain in stage fixture_fake_clock; reference proof, hidden from routers)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_affine_01 (n x : ℕ) :
    ((fun y : ℕ => y + 14)^[n] x) % 7 = x % 7 := by
  -- @step:inv_intro
  have hstep : ∀ y : ℕ, (fun y : ℕ => y % 7) ((fun y : ℕ => y + 14) y) = (fun y : ℕ => y % 7) y := by
    -- @step:inv_step
    intro y; dsimp only; omega
  -- @step:inv_conclude
  exact RsiLean.inv_iterate (fun y : ℕ => y + 14) (fun y : ℕ => y % 7) hstep n x

end RsiLean.Fixture
