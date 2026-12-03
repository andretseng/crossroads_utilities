"""Period-average voltage and bus current of one half-bridge leg from its upper-switch on-fraction D, printed after the compare
formulas by compare_context. Idc_A runs 29-32: (0.5 + d)*Vdc was read as measured from the bus midpoint, and the upper diode was said
to carry no bus current."""

SENTENCE = ("  Half-bridge reference rule (physics, not read from this build; ideal switching, before dead time): if a high fraction D is the upper "
               "switch's on-fraction of a leg across Vdc, the leg's period-average voltage is D*Vdc measured from the NEGATIVE rail and (D - 0.5)*Vdc "
               "measured from the bus MIDPOINT. A quantity 0.5 + d therefore gives (0.5 + d)*Vdc from the negative rail and d*Vdc from the midpoint. "
               "Bus current of a leg (phase current i_k, positive out of the leg): while the leg is connected to the POSITIVE rail it carries i_k "
               "from the bus whatever conducts, the upper switch (i_k > 0) or the upper diode (i_k < 0, current returned to the bus); while it is "
               "connected to the negative rail it carries 0 from the positive rail, switch or lower diode alike. Over a period the leg's "
               "average is D*i_k. A limit applied to the compare count bounds the register value only, not the software value it was computed from.")
