"""Shared exact paired comparison for RI3 research; no I/O or model weights."""
def compare_direction(candidate, baseline):
    return (candidate > baseline) - (candidate < baseline)


def self_test():
    from fractions import Fraction
    assert compare_direction(1, 0) == 1
    assert compare_direction(0, 1) == -1
    assert compare_direction(Fraction(1, 3), Fraction(2, 6)) == 0
    assert compare_direction(Fraction(1, 3), Fraction(1, 2)) == -1
    print("RI3 shared comparison tests passed")


if __name__ == "__main__":
    self_test()
