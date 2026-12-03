"""Period-average voltage and bus current of one half-bridge leg from its upper-switch on-fraction D, printed after the compare
formulas by compare_context. Idc_A runs 29-32: (0.5 + d)*Vdc was read as measured from the bus midpoint, and the upper diode was said
to carry no bus current."""

SENTENCE = ("  Half-bridge reference rule (physics, not read from this build; ideal switching, before dead time): if a high fraction D is the upper "
               "switch's on-fraction of a leg across Vdc, the leg's period-average voltage is D*Vdc measured from the NEGATIVE rail and (D - 0.5)*Vdc "
               "measured from the bus MIDPOINT. A quantity 0.5 + d therefore gives (0.5 + d)*Vdc from the negative rail and d*Vdc from the midpoint. "
               "Bus current of a leg (true phase current i_true,k, positive out of the leg): while the leg is connected to the POSITIVE rail it carries i_true,k "
               "from the bus whatever conducts, the upper switch (i_k > 0) or the upper diode (i_k < 0, current returned to the bus); while it is "
               "connected to the negative rail it carries 0 from the positive rail, switch or lower diode alike. Over a period the leg's "
               "average is D*i_true,k. A limit applied to the compare count bounds the register value only, not the software value it was computed from.")


def _bus(D, i):
    return sum(Dk * ik for Dk, ik in zip(D, i))


def measured_sum_note() -> str:
    """Idc_A runs 35, 37, 38 (2026-12-03): from sum(D_k*i_k) = sum(d_k*i_k) + 0.5*sum(i_k) the model wrote that a measured current
    sum (or its residual) gives the dropped 0.5*sum(i) term or the offset error. The dropped term holds the TRUE currents; a measured
    sum also holds the offset errors. Two cases with the same measured sum are computed here, so the sentence is a result, not a rule."""
    d = (0.3, 0.1, -0.1)
    D = tuple(0.5 + x for x in d)
    rows = []
    for true, err in (((1.0, -0.5, -0.5), (0.1, 0.1, 0.1)), ((1.0, -0.4, -0.3), (0.0, 0.0, 0.0))):
        meas = tuple(t + e for t, e in zip(true, err))
        bus = _bus(D, true)                                   # the leg rule with the true currents
        est = sum(dk * mk for dk, mk in zip(d, meas))         # sum(d_k * measured i_k)
        rows.append((true, err, round(sum(meas), 9), round(0.5 * sum(true), 9), round(bus - est, 9)))
    (t1, e1, m1, h1, x1), (t2, e2, m2, h2, x2) = rows
    assert m1 == m2 and x1 != x2
    return ("  True current sum vs. measurement error (D_k = 0.5 + d_k, d = (0.3, 0.1, -0.1)): a nonzero sum of MEASURED currents i_meas,k "
            "does NOT mean the 0.5*sum(i_true,k) term is nonzero and does NOT give the error in sum(d_k*i_meas,k). With i_meas,k = i_true,k + e_k, "
            "true bus current sum(D_k*i_true,k) minus sum(d_k*i_meas,k) equals 0.5*sum(i_true,k) - sum(d_k*e_k): sensor errors enter ONLY through "
            "-sum(d_k*e_k), never through 0.5*sum(i_meas,k). "
            f"Computed: (1) i_true = {t1} (sum 0), sensor offsets e = {e1}: sum(i_meas) = {m1}, 0.5*sum(i_true) = {h1}, error = {x1}; "
            f"(2) i_true = {t2} (sum {round(sum(t2), 9)}, a physical return path), e = {e2}: same sum(i_meas) = {m2}, 0.5*sum(i_true) = {h2}, error = {x2}.")
