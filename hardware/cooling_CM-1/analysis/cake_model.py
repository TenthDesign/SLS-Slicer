"""
cake_model.py  -  3D transient thermal + Darcy-flow model of the SLS rev2 build-bin powder cake
=================================================================================================

What it models
--------------
* One quarter of the 95.25 x 95.25 mm build bore (symmetry planes at x = 0 and y = 0), cake height H.
* Powder cake as a porous medium.  Gas and powder are treated as one temperature (local thermal
  equilibrium).  That is justified because the particle thermal time constant is ~0.015 s and the
  gas-to-particle NTU across one 2 mm cell is > 1e3.
* Energy:   (rho c)_eff dT/dt + cp_air * (mass flux . grad T) = div(k grad T)
* Flow:     compressible Darcy flow.  Mass flux  m'' = -(k / (2 mu R T)) grad(p^2),  div(m'') = 0
            Air enters through the top surface (hood, p = p_atm) and leaves through the felt filter
            and the perforated zone of the piston into the plenum (p = p_plenum).
* Lumped nodes: aluminium wall (with heater pads + insulation), piston top plate (with the felt),
  the under-piston plenum / bottom plate, and the hood + deck.
* Line + pump: hot hose, copper coil, HEPA filter, fittings and a diaphragm pump curve.  The plenum
  pressure is found every flow update by balancing cake + leak flow against what the pump delivers.
* A simple controller reproduces each cooling strategy (passive, ramped, wall chill, staged flow...).

All units SI unless the name says otherwise (mm, degC, L/min, kPa).
"""
import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as spla
from scipy.optimize import brentq
from dataclasses import dataclass, field

R_AIR = 287.05          # J/kg K
CP_AIR = 1007.0         # J/kg K
P_ATM = 101325.0        # Pa
SIGMA = 5.670e-8


def mu_air(T_c):
    """Dynamic viscosity of air (Sutherland). T in degC -> Pa s"""
    T = np.asarray(T_c) + 273.15
    return 1.716e-5 * (T / 273.15) ** 1.5 * (273.15 + 110.4) / (T + 110.4)


def k_air(T_c):
    T = np.asarray(T_c) + 273.15
    return 0.0241 * (T / 273.15) ** 0.81


# ---------------------------------------------------------------------------------------------
@dataclass
class Params:
    # geometry
    bore: float = 95.25e-3            # m, inside of the build bin
    H: float = 115e-3                 # m, cake height (full build = 115 mm travel)
    n_xy: int = 24                    # cells across the half-bore
    dz_target: float = 2.0e-3
    plate: float = 88.9e-3            # piston top plate (square)
    perf_half: float = 28.6e-3        # half-width of the perforated + lateral-spread zone (9 x 9 holes at 6.35 mm, +3 mm)
    # powder (PA12 SLS grade)
    rho_bulk: float = 450.0           # kg/m3 (EOS PA2200 0.43-0.45 g/cm3; Sinterit 0.505)
    k_powder_40: float = 0.090        # W/m K at 40 C   (Yuan et al. 2011: 0.09-0.11 in N2, 40-170 C)
    k_powder_170: float = 0.110       # W/m K at 170 C
    cp_25: float = 1650.0             # J/kg K at 25 C  (NETZSCH DSC: ~1.7 -> 2.5-2.7 kJ/kg K over the hot range)
    cp_slope: float = 6.0             # J/kg K per K
    perm: float = 5e-12               # m2, Darcy permeability (Kozeny-Carman central estimate, UNMEASURED)
    # solid part (sintered PA12)
    rho_part: float = 1010.0
    k_part: float = 0.25
    # felt filter + support mesh (on top of the piston plate)
    felt_t: float = 1.5e-3
    felt_perm: float = 2.0e-11        # m2 (typ. PTFE needle felt ~15-25 cfm/ft2 @ 0.5 in w.c.)
    felt_R_th: float = 0.03           # m2K/W, felt + contact (thermal)
    # piston (lumped, full bore values)
    C_piston: float = 160.0           # J/K  top plate + clamp bars + felt
    U_piston_down: float = 5.0        # W/m2K, plate -> under-piston space (9.5 mm air gap + low-e Al, or blanket)
    eps_gas_piston: float = 0.6       # gas <-> piston plate heat exchange effectiveness
    # under-piston space / bottom plate (lumped)
    C_below: float = 300.0            # J/K
    UA_below_amb: float = 0.15        # W/K
    eps_gas_below: float = 0.3
    # wall (lumped, full bore)
    C_wall_area: float = 10.0e3       # J/m2K  (3.175 mm Al 7.7 kJ + silicone pads ~2.5 kJ)
    h_contact: float = 1000.0         # W/m2K powder/wall contact
    U_wall_ins: float = 2.5           # W/m2K, through 12 mm ceramic-fibre wrap to the lower bay
    wall_heater_W: float = 200.0      # W max (4 pads)
    U_wall_jacket: float = 300.0      # W/m2K, liquid jacket (wall-chill option)
    # hood + deck (lumped)
    C_hood: float = 3000.0            # J/K
    UA_hood_amb: float = 2.0          # W/K
    h_top: float = 6.0                # W/m2K surface -> hood (radiation to low-e shell + convection)
    lamp_W: float = 200.0             # W reaching the build area (of 600 W lamps)
    # ambient
    T_amb: float = 28.0
    # flow line (full system)
    leak_frac: float = 0.05           # plenum leak as a fraction of nominal cake flow at the same dp
    # pump curve: Q = Q0 (1 - vac/Pmax)^n in actual L/min at the inlet.  n = 1.7 fits the KNF N838 datasheet curve
    # (32 L/min free; ~21 @ -20 kPa, ~12.5 @ -40, ~5.5 @ -60).  Default = VN-C4 24 V at its maker's conservative
    # rating (25-27 L/min, -89 kPa), not the 40 L/min Amazon listing claim.
    pump_Q0_lpm: float = 26.0
    pump_Pmax_kPa: float = 88.0
    pump_n: float = 1.7
    # numerics
    dt: float = 3.0
    flow_update_s: float = 60.0
    record_s: float = 60.0
    # options
    parts: list = field(default_factory=list)       # list of (x0,x1,y0,y1,z0,z1) in m, full-bore coords centred on axis
    channel_gap_mm: float = 0.0       # free perimeter gap at the wall (bypass), mm
    T0: float = 170.0                 # degC initial cake temperature
    T0_hood: float = 165.0


def cp_powder(T, P):
    return P.cp_25 + P.cp_slope * (T - 25.0)


def k_powder(T, P):
    return P.k_powder_40 + (P.k_powder_170 - P.k_powder_40) * (T - 40.0) / 130.0


# ---------------------------------------------------------------------------------------------
class Line:
    """Hot hose + coil + HEPA + fittings + pump.  Returns the pump-side pressure for a mass flow."""

    def __init__(self, P: Params, hepa_dp_kPa_at_30lpm=2.0):
        # (name, length m, inner diameter m, K minor, temperature key 'hot'|'cold')
        self.segs = [
            ("bulkhead + elbow (1/4 NPT)", 0.06, 7.0e-3, 1.5, "hot"),
            ("silicone hose in cartridge 3/8 ID", 0.5, 9.5e-3, 0.5, "hot"),
            ("barbs x2 (3/8)", 0.04, 6.4e-3, 2.0, "hot"),
            ("hose to cooling unit 3/8 ID", 1.5, 9.5e-3, 0.5, "hot"),
            ("copper coil 3/8 OD (7.9 ID, 2.4 m, x1.3 Dean)", 2.4 * 1.3, 7.9e-3, 1.0, "mid"),
            ("vinyl + tee + barbs", 0.6, 9.5e-3, 3.0, "cold"),
        ]
        self.hepa_r = hepa_dp_kPa_at_30lpm * 1e3 / (30.0 / 60000.0)  # Pa per (m3/s) at ~atm density
        self.P = P

    @staticmethod
    def _f(Re):
        Re = max(Re, 1.0)
        if Re < 2300:
            return 64.0 / Re
        if Re > 4000:
            return 0.316 * Re ** -0.25
        w = (Re - 2300) / 1700
        return (1 - w) * 64 / 2300 + w * 0.316 * 4000 ** -0.25

    def dp(self, mdot, p_in, T_hot):
        """pressure drop from the plenum to the pump inlet.  mdot kg/s, p_in Pa at the plenum."""
        p = p_in
        Ts = {"hot": T_hot, "mid": 0.5 * (T_hot + 30.0), "cold": 30.0}
        out = []
        for name, L, D, K, tk in self.segs:
            T = Ts[tk]
            if p < 5000.0:                       # line choked: no physical solution at this flow
                return p_in, out
            rho = p / (R_AIR * (T + 273.15))
            A = np.pi * D * D / 4
            v = mdot / (rho * A)
            Re = rho * v * D / float(mu_air(T))
            d = (self._f(Re) * L / D + K) * 0.5 * rho * v * v
            out.append((name, d))
            p -= d
        # HEPA (laminar media, scale with volumetric flow and viscosity)
        rho = p / (R_AIR * 303.15)
        Q = mdot / rho
        d = self.hepa_r * Q
        out.append(("HEPA filter", d))
        p -= d
        return p_in - p, out


def pump_mdot(p_inlet, s, P: Params, T_pump=30.0):
    """diaphragm pump: actual inlet volume flow falls linearly with vacuum; s = speed fraction (PWM)"""
    vac = P_ATM - p_inlet
    Pmax = P.pump_Pmax_kPa * 1e3
    q = s * P.pump_Q0_lpm / 60000.0 * max(0.0, 1.0 - vac / Pmax) ** P.pump_n
    return q * p_inlet / (R_AIR * (T_pump + 273.15))


# ---------------------------------------------------------------------------------------------
class CakeModel:
    def __init__(self, P: Params):
        self.P = P
        a = P.bore / 2
        self.nx = self.ny = P.n_xy
        self.dx = self.dy = a / P.n_xy
        self.nz = max(4, int(round(P.H / P.dz_target)))
        self.dz = P.H / self.nz
        nx, ny, nz = self.nx, self.ny, self.nz
        self.xc = (np.arange(nx) + 0.5) * self.dx
        self.yc = (np.arange(ny) + 0.5) * self.dy
        self.zc = (np.arange(nz) + 0.5) * self.dz
        X, Y, Z = np.meshgrid(self.xc, self.yc, self.zc, indexing="ij")
        self.X, self.Y, self.Z = X, Y, Z
        # parts
        part = np.zeros((nx, ny, nz), bool)
        for (x0, x1, y0, y1, z0, z1) in P.parts:      # full-bore coordinates, centred on the bin axis
            part |= (X >= x0) & (X <= x1) & (Y >= y0) & (Y <= y1) & (Z >= z0) & (Z <= z1)
        self.part = part
        self.V = self.dx * self.dy * self.dz
        self.Ax, self.Ay, self.Az = self.dy * self.dz, self.dx * self.dz, self.dx * self.dy
        # permeability field
        kp = np.full((nx, ny, nz), P.perm)
        kp[part] = 0.0
        if P.channel_gap_mm > 0:
            w = P.channel_gap_mm * 1e-3
            k_gap = (w ** 3 / 12.0) / self.dx          # slot of width w smeared over a wall cell
            kp[-1, :, :] += k_gap
            kp[:, -1, :] += k_gap
        self.kperm = kp
        # bottom masks
        self.on_plate = (np.abs(X[:, :, 0]) <= P.plate / 2) & (np.abs(Y[:, :, 0]) <= P.plate / 2)
        self.open_bot = (np.abs(X[:, :, 0]) <= P.perf_half) & (np.abs(Y[:, :, 0]) <= P.perf_half)
        # state: end-of-print profile.  Bulk held at the wall set-point (T0 - 10), the last few mm near the
        # process temperature T0 (just printed), the first layers cooler near the unheated piston.
        Hm = P.H
        self.T = (P.T0 - 10.0) + 10.0 * np.exp(-(Hm - Z) / 5e-3) - 12.0 * np.exp(-Z / 15e-3)
        self.T_wall = P.T0 - 10.0
        self.T_pist = P.T0 - 22.0
        self.T_below = P.T0 - 60.0
        self.T_hood = P.T0_hood
        self.t = 0.0
        self.mf = None            # face mass fluxes
        self.p_pl = P_ATM
        self.mdot = 0.0
        self.s = 0.0
        self.line = Line(P)
        self.G = 0.0
        self.G_leak = None
        self.psi = None
        self.flow_factor_sol = None
        self.T_gas_out = self.T_below
        # quarter areas
        self.A_quarter = (P.bore / 2) ** 2
        self.A_wall_q = 2 * (P.bore / 2) * P.H        # two half faces in the quarter

    # ----------------------------------------------------------------- material properties
    def rhoc(self):
        P = self.P
        cp = cp_powder(self.T, P)
        rc = P.rho_bulk * cp
        rc[self.part] = P.rho_part * cp[self.part]
        return rc

    def kth(self):
        k = k_powder(self.T, self.P)
        k[self.part] = self.P.k_part
        return k

    # ----------------------------------------------------------------- flow solve
    def solve_flow_shape(self):
        """solve psi (normalised p^2) with psi=1 at the top surface and psi=0 in the plenum.
        Returns face coefficient arrays and G_q (kg/s per Pa^2) for the quarter."""
        P = self.P
        nx, ny, nz = self.nx, self.ny, self.nz
        N = nx * ny * nz
        idx = np.arange(N).reshape(nx, ny, nz)
        T = self.T
        # cell coefficient k/(2 mu R T)
        cc = self.kperm / (2.0 * mu_air(T) * R_AIR * (T + 273.15))

        def harm(a, b):
            with np.errstate(divide="ignore", invalid="ignore"):
                h = np.where((a > 0) & (b > 0), 2 * a * b / (a + b), 0.0)
            return h

        cx = harm(cc[:-1], cc[1:]) * self.Ax / self.dx
        cy = harm(cc[:, :-1], cc[:, 1:]) * self.Ay / self.dy
        cz = harm(cc[:, :, :-1], cc[:, :, 1:]) * self.Az / self.dz
        # boundary: top (to psi=1 at distance dz/2)
        ctop = cc[:, :, -1] * self.Az / (self.dz / 2)
        # bottom: through powder half cell + felt to plenum (psi = 0)
        mu_b = mu_air(T[:, :, 0])
        rt_b = 2.0 * R_AIR * (T[:, :, 0] + 273.15)
        with np.errstate(divide="ignore"):
            res = (self.dz / 2) / np.where(self.kperm[:, :, 0] > 0, self.kperm[:, :, 0], np.inf) + P.felt_t / P.felt_perm
        cbot = np.where(self.open_bot & (self.kperm[:, :, 0] > 0), self.Az / (mu_b * rt_b * res), 0.0)

        rows, cols, vals = [], [], []
        diag = np.zeros((nx, ny, nz))

        def add(c, a_idx, b_idx, sl_a, sl_b):
            m = c > 0
            ia, ib, cv = a_idx[m], b_idx[m], c[m]
            rows.extend([ia, ib]); cols.extend([ib, ia]); vals.extend([-cv, -cv])
            np.add.at(diag.reshape(-1), ia, cv)
            np.add.at(diag.reshape(-1), ib, cv)

        add(cx, idx[:-1], idx[1:], None, None)
        add(cy, idx[:, :-1], idx[:, 1:], None, None)
        add(cz, idx[:, :, :-1], idx[:, :, 1:], None, None)
        diag[:, :, -1] += ctop
        diag[:, :, 0] += cbot
        rhs = np.zeros((nx, ny, nz))
        rhs[:, :, -1] += ctop * 1.0
        d = diag.reshape(-1)
        # isolate cells with no connection (inside parts) -> fix psi = 0
        iso = d <= 0
        d = np.where(iso, 1.0, d)
        rows.append(np.arange(N)); cols.append(np.arange(N)); vals.append(d)
        A = sp.csr_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(N, N))
        # SPD system -> Jacobi-preconditioned conjugate gradient, warm-started from the last solution
        Minv = sp.diags(1.0 / A.diagonal())
        if getattr(self, "psi", None) is None:
            x0 = np.broadcast_to(self.zc / self.P.H, (nx, ny, nz)).reshape(-1).copy()
        else:
            x0 = self.psi.reshape(-1)
        sol, info = spla.cg(A, rhs.reshape(-1), x0=x0, rtol=1e-9, maxiter=20000, M=Minv)
        if info != 0:
            sol = spla.spsolve(A.tocsc(), rhs.reshape(-1))
        psi = sol.reshape(nx, ny, nz)
        psi[iso.reshape(nx, ny, nz)] = 0.0
        # face mass fluxes per unit (p_atm^2 - p_pl^2): positive in +x, +y, +z
        self.fx = cx * (psi[:-1] - psi[1:])
        self.fy = cy * (psi[:, :-1] - psi[:, 1:])
        self.fz = cz * (psi[:, :, :-1] - psi[:, :, 1:])
        self.ftop = ctop * (1.0 - psi[:, :, -1])        # into the top cells (downward from hood)
        self.fbot = cbot * (psi[:, :, 0] - 0.0)          # out of the bottom cells into the plenum
        Gq = self.fbot.sum()
        self.G = 4.0 * Gq          # full bore
        self.psi = psi
        return self.G

    def operating_point(self, s):
        """find plenum pressure for pump speed s; returns (p_pl, mdot_cake_full, mdot_leak, p_pump, dp_line)"""
        P = self.P
        if s <= 0:
            return P_ATM, 0.0, 0.0, P_ATM, 0.0
        G = self.G
        Gl = self.G_leak

        def resid(p_pl):
            m_c = G * (P_ATM ** 2 - p_pl ** 2)
            m_l = Gl * (P_ATM ** 2 - p_pl ** 2)
            m = m_c + m_l
            dpl, _ = self.line.dp(m, p_pl, self.T_gas_out)
            p_pump = p_pl - dpl
            if p_pump <= 1000:
                return -1.0
            return pump_mdot(p_pump, s, P) - m

        # the physical operating point is the FIRST sign change going from zero vacuum upward
        vmax = P.pump_Pmax_kPa * 1e3 * 0.999
        v_prev, v = 0.0, 20.0
        p_pl = P_ATM - vmax
        while v < vmax:
            if resid(P_ATM - v) <= 0:
                p_pl = brentq(resid, P_ATM - v, P_ATM - v_prev - 1e-3, xtol=1.0)
                break
            v_prev, v = v, min(vmax, v * 1.25 + 20.0)
        m_c = G * (P_ATM ** 2 - p_pl ** 2)
        m_l = Gl * (P_ATM ** 2 - p_pl ** 2)
        dpl, _ = self.line.dp(m_c + m_l, p_pl, self.T_gas_out)
        return p_pl, m_c, m_l, p_pl - dpl, dpl

    def speed_for_flow(self, mdot_target):
        """smallest pump speed that gives the target cake mass flow (kg/s)"""
        if mdot_target <= 0:
            return 0.0
        f = lambda s: self.operating_point(s)[1] - mdot_target
        if f(1.0) < 0:
            return 1.0
        return brentq(f, 1e-4, 1.0, xtol=1e-4)

    # ----------------------------------------------------------------- one time step
    def step(self, ctrl):
        P = self.P
        dt = self.dt
        T = self.T
        rc = self.rhoc()
        k = self.kth()
        Q = np.zeros_like(T)           # W into each cell (quarter)

        # conduction interior
        kx = 2 * k[:-1] * k[1:] / (k[:-1] + k[1:])
        qx = kx * self.Ax / self.dx * (T[:-1] - T[1:])
        Q[:-1] -= qx; Q[1:] += qx
        ky = 2 * k[:, :-1] * k[:, 1:] / (k[:, :-1] + k[:, 1:])
        qy = ky * self.Ay / self.dy * (T[:, :-1] - T[:, 1:])
        Q[:, :-1] -= qy; Q[:, 1:] += qy
        kz = 2 * k[:, :, :-1] * k[:, :, 1:] / (k[:, :, :-1] + k[:, :, 1:])
        qz = kz * self.Az / self.dz * (T[:, :, :-1] - T[:, :, 1:])
        Q[:, :, :-1] -= qz; Q[:, :, 1:] += qz

        # wall faces (east x = a, north y = a)
        gw_x = self.Ax / (self.dx / 2 / k[-1] + 1 / P.h_contact)
        gw_y = self.Ay / (self.dy / 2 / k[:, -1] + 1 / P.h_contact)
        qwx = gw_x * (self.T_wall - T[-1]); Q[-1] += qwx
        qwy = gw_y * (self.T_wall - T[:, -1]); Q[:, -1] += qwy
        q_to_wall = -(qwx.sum() + qwy.sum())

        # bottom face -> piston plate (through felt)
        gb = np.where(self.on_plate, self.Az / (self.dz / 2 / k[:, :, 0] + P.felt_R_th), 0.0)
        qb = gb * (self.T_pist - T[:, :, 0]); Q[:, :, 0] += qb
        q_to_piston_cond = -qb.sum()

        # top face
        lamps = ctrl["lamps_on"] and (T[:, :, -1].mean() < ctrl["T_top_set"])
        if lamps:
            T_surf = ctrl["T_top_set"]
            gt = self.Az / (self.dz / 2 / k[:, :, -1])
            qt = gt * (T_surf - T[:, :, -1]); Q[:, :, -1] += qt
            T_in_gas = T_surf
            q_lamp_cond = qt.sum()
        else:
            gt = self.Az / (self.dz / 2 / k[:, :, -1] + 1.0 / P.h_top)
            qt = gt * (self.T_hood - T[:, :, -1]); Q[:, :, -1] += qt
            T_in_gas = self.T_hood
            q_lamp_cond = 0.0
        q_top_to_hood = 0.0 if lamps else -qt.sum()

        # advection (upwind), only if flowing
        mdot_q = 0.0
        q_gas_out_q = 0.0
        if self.mdot > 0 and self.mf_scale > 0:
            sc = self.mf_scale * CP_AIR
            fx, fy, fz = self.fx * sc, self.fy * sc, self.fz * sc
            ex = np.where(fx > 0, fx * T[:-1], fx * T[1:])
            Q[:-1] -= ex; Q[1:] += ex
            ey = np.where(fy > 0, fy * T[:, :-1], fy * T[:, 1:])
            Q[:, :-1] -= ey; Q[:, 1:] += ey
            ez = np.where(fz > 0, fz * T[:, :, :-1], fz * T[:, :, 1:])
            Q[:, :, :-1] -= ez; Q[:, :, 1:] += ez
            ftop = self.ftop * sc
            Q[:, :, -1] += ftop * T_in_gas
            fbot = self.fbot * sc
            Q[:, :, 0] -= fbot * T[:, :, 0]
            q_gas_out_q = (fbot * T[:, :, 0]).sum()           # W carried out (quarter), referenced to 0 C
            mdot_q = fbot.sum() / CP_AIR
            if lamps:
                q_lamp_cond += (ftop * (T_in_gas - self.T_hood)).sum()

        # update cake
        self.T = T + dt * Q / (rc * self.V)

        # ---- piston plate (lumped, quarter share = 1/4)
        Cp = P.C_piston / 4
        A_pl_q = (P.plate / 2) ** 2
        q_pist_down = P.U_piston_down * A_pl_q * (self.T_pist - self.T_below)
        T_gas_bot = (q_gas_out_q / (mdot_q * CP_AIR)) if mdot_q > 0 else self.T_pist
        q_gas_pist = P.eps_gas_piston * mdot_q * CP_AIR * (T_gas_bot - self.T_pist) if mdot_q > 0 else 0.0
        T_gas_after_pist = T_gas_bot - (q_gas_pist / (mdot_q * CP_AIR) if mdot_q > 0 else 0.0)
        self.T_pist += dt * (q_to_piston_cond + q_gas_pist - q_pist_down) / Cp

        # ---- under-piston space (lumped, quarter share)
        Cb = P.C_below / 4
        q_below_amb = P.UA_below_amb / 4 * (self.T_below - P.T_amb)
        q_gas_below = P.eps_gas_below * mdot_q * CP_AIR * (T_gas_after_pist - self.T_below) if mdot_q > 0 else 0.0
        self.T_below += dt * (q_pist_down + q_gas_below - q_below_amb) / Cb
        if mdot_q > 0:
            self.T_gas_out = T_gas_after_pist - q_gas_below / (mdot_q * CP_AIR)
        else:
            self.T_gas_out = self.T_below

        # ---- wall (lumped, quarter)
        Cw = P.C_wall_area * self.A_wall_q
        if ctrl.get("wall_mode", "insulated") == "jacket":
            U, T_out = P.U_wall_jacket, ctrl.get("T_coolant", 20.0)
        else:
            U, T_out = P.U_wall_ins, P.T_amb
        q_wall_out = U * self.A_wall_q * (self.T_wall - T_out)
        Tw_new = self.T_wall + dt * (q_to_wall - q_wall_out) / Cw
        heater_W_q = 0.0
        if ctrl["heaters_on"] and Tw_new < ctrl["T_wall_set"]:
            need = (ctrl["T_wall_set"] - Tw_new) * Cw / dt
            heater_W_q = min(need, P.wall_heater_W / 4)
            Tw_new += heater_W_q * dt / Cw
        self.T_wall = Tw_new

        # ---- hood + deck (lumped, whole machine), losses to ambient and gains from the cake top
        q_hood_amb = P.UA_hood_amb * (self.T_hood - P.T_amb)
        q_gas_hood = 4 * mdot_q * CP_AIR * (self.T_hood - P.T_amb) * 0.5   # make-up air enters the hood at ~ambient
        if ctrl["lamps_on"]:
            # lamps hold the hood air ~10 C under the surface set-point (it can still cool on its own if hotter)
            target = ctrl["T_top_set"] - 10.0
            T_free = self.T_hood + dt * (4 * q_top_to_hood - q_hood_amb - q_gas_hood) / P.C_hood
            self.T_hood = max(T_free, target)
        else:
            self.T_hood += dt * (4 * q_top_to_hood - q_hood_amb - q_gas_hood) / P.C_hood

        self.t += dt
        self.last = dict(heater_W=4 * heater_W_q, lamp_W=4 * q_lamp_cond, mdot=4 * mdot_q,
                         q_gas_out=4 * q_gas_out_q)

    # ----------------------------------------------------------------- run
    def run(self, controller, t_end=12 * 3600, stop_T=50.0, snap_times=(), verbose=False):
        P = self.P
        # stable time step
        rc_min = P.rho_bulk * cp_powder(25.0, P)
        kmax = max(P.k_powder_170, P.k_part)
        alpha = kmax / rc_min
        dt_max = 1.0 / (2 * alpha * (2 / self.dx ** 2 + 1 / self.dz ** 2))
        self.dt = min(P.dt, 0.45 * dt_max)
        # nominal conductance for the leak model
        self.solve_flow_shape()
        self.G_nom = self.G
        self.G_leak = P.leak_frac * self.G_nom
        self.mf_scale = 0.0
        rec = {k: [] for k in ("t", "Tmax", "Tmin", "Tmean", "T_core", "T_wallprobe", "T_bot", "T_top", "T_wall",
                               "T_pist", "T_hood", "T_gas_out", "mdot", "slpm", "vac_kPa", "pump_vac_kPa", "s",
                               "heater_W", "lamp_W", "stage", "lat_dT", "Tset")}
        snaps = {}
        snap_times = sorted(snap_times)
        next_flow = 0.0
        next_rec = 0.0
        # warp metrics
        max_rate_hot = 0.0
        max_lat_hot = 0.0
        max_vgrad_hot = 0.0
        T_prev = self.T.copy()
        t_prev = 0.0
        done_t = None
        hist = []
        M = dict(rate_cryst=0.0, rate_warm=0.0, lat_cryst=0.0, lat_warm=0.0, vert20=0.0, t130=None, t70=None, t50=None)
        E = dict(heat_Wh=0.0, pump_Wh=0.0)
        # probe indices
        kmid = self.nz // 2
        iw = int(round((P.bore / 2 - 15e-3) / self.dx))     # 15 mm from wall, on the centre line
        ib = max(0, int(round(5e-3 / self.dz)))              # 5 mm above piston
        it = self.nz - 1 - max(0, int(round(10e-3 / self.dz)))
        while self.t < t_end:
            ctrl = controller(self.t, self)
            if self.t >= next_flow:
                if ctrl["pump_s"] > 0 or ctrl.get("mdot_target", 0) > 0:
                    self.solve_flow_shape()
                    if ctrl.get("mdot_target", 0) > 0:
                        s = self.speed_for_flow(ctrl["mdot_target"])
                        s = min(s, ctrl.get("pump_s_max", 1.0))
                    else:
                        s = ctrl["pump_s"]
                    p_pl, m_c, m_l, p_pump, dpl = self.operating_point(s)
                    self.s, self.p_pl, self.mdot = s, p_pl, m_c
                    self.p_pump = p_pump
                    self.mf_scale = P_ATM ** 2 - p_pl ** 2
                else:
                    self.s, self.p_pl, self.mdot, self.mf_scale, self.p_pump = 0.0, P_ATM, 0.0, 0.0, P_ATM
                next_flow += P.flow_update_s
            self.step(ctrl)
            if self.t >= next_rec:
                T = self.T
                hist.append((self.t, T.copy()))
                # 30-minute averaged cooling rate (C/h), 99th percentile over cells in each band
                while len(hist) > 1 and self.t - hist[0][0] > 1800.0 + 1e-6:
                    hist.pop(0)
                if self.t - hist[0][0] >= 1799.0:
                    rate = (hist[0][1] - T) / ((self.t - hist[0][0]) / 3600.0)
                    for key, lo, hi in (("rate_cryst", 130.0, 175.0), ("rate_warm", 70.0, 130.0)):
                        sel = (T > lo) & (T <= hi) & (~self.part)
                        if sel.sum() > 20:
                            M[key] = max(M[key], float(np.percentile(rate[sel], 99)))
                # in-plane spread per layer, by layer mean temperature band
                lm = T.mean(axis=(0, 1))
                spread = T.max(axis=(0, 1)) - T.min(axis=(0, 1))
                for key, lo, hi in (("lat_cryst", 130.0, 999.0), ("lat_warm", 70.0, 130.0)):
                    sel = (lm > lo) & (lm <= hi)
                    if sel.any():
                        M[key] = max(M[key], float(spread[sel].max()))
                # vertical difference over 20 mm of height (what a 20 mm tall part spans), cells above 70 C
                n20 = max(1, int(round(20e-3 / self.dz)))
                if self.nz > n20:
                    dv = np.abs(T[:, :, n20:] - T[:, :, :-n20])
                    hotv = np.maximum(T[:, :, n20:], T[:, :, :-n20]) > 70.0
                    if hotv.any():
                        M["vert20"] = max(M["vert20"], float(np.percentile(dv[hotv], 99)))
                tmax_now = float(T[~self.part].max()) if (~self.part).any() else float(T.max())
                for key, thr in (("t130", 130.0), ("t70", 70.0), ("t50", 50.0)):
                    if M[key] is None and tmax_now <= thr:
                        M[key] = self.t
                E["heat_Wh"] += (self.last["heater_W"] + self.last["lamp_W"]) * P.record_s / 3600.0
                E["pump_Wh"] += self.s * 42.0 * P.record_s / 3600.0
                T_prev = T.copy(); t_prev = self.t
                rec["t"].append(self.t)
                rec["Tmax"].append(float(T[~self.part].max()) if (~self.part).any() else float(T.max()))
                rec["Tmin"].append(float(T.min()))
                rec["Tmean"].append(float(T.mean()))
                rec["T_core"].append(float(T[0, 0, kmid]))
                rec["T_wallprobe"].append(float(T[iw, 0, kmid]))
                rec["T_bot"].append(float(T[0, 0, ib]))
                rec["T_top"].append(float(T[0, 0, it]))
                rec["T_wall"].append(self.T_wall)
                rec["T_pist"].append(self.T_pist)
                rec["T_hood"].append(self.T_hood)
                rec["T_gas_out"].append(self.T_gas_out)
                rec["mdot"].append(self.mdot)
                rec["slpm"].append(self.mdot / 1.204 * 60000.0)          # standard L/min (20 C, 1 atm)
                rec["vac_kPa"].append((P_ATM - self.p_pl) / 1e3)
                rec["pump_vac_kPa"].append((P_ATM - getattr(self, "p_pump", P_ATM)) / 1e3)
                rec["s"].append(self.s)
                rec["heater_W"].append(self.last["heater_W"])
                rec["lamp_W"].append(self.last["lamp_W"])
                rec["stage"].append(ctrl.get("stage", 0))
                lm = T.mean(axis=(0, 1))
                rec["lat_dT"].append(float((T.max(axis=(0, 1)) - T.min(axis=(0, 1))).max()))
                rec["Tset"].append(ctrl.get("T_top_set", np.nan) if ctrl["lamps_on"] else np.nan)
                next_rec += P.record_s
                while snap_times and self.t >= snap_times[0]:
                    snaps[snap_times.pop(0)] = T[:, 0, :].copy()   # x-z slice through the axis (y = 0 symmetry plane)
                if verbose and int(self.t) % 1800 < P.record_s:
                    print(f"t={self.t/3600:5.2f} h  Tmax={rec['Tmax'][-1]:6.1f}  stage={ctrl.get('stage')}  "
                          f"slpm={rec['slpm'][-1]:5.1f}  vac={rec['vac_kPa'][-1]:5.1f}")
                if done_t is None and rec["Tmax"][-1] <= stop_T:
                    done_t = self.t
                    break
        out = {k: np.array(v) for k, v in rec.items()}
        out["done_t"] = done_t
        out["metrics"] = M
        out["energy"] = E
        out["max_rate_hot"] = max_rate_hot
        out["max_lat_hot"] = max_lat_hot
        out["max_vgrad_hot"] = max_vgrad_hot
        out["snaps"] = snaps
        out["xc"] = self.xc; out["zc"] = self.zc
        out["G"] = self.G
        return out


# ---------------------------------------------------------------------------------------------
# Controllers (cooling strategies)
def ctrl_passive_off():
    def c(t, m):
        return dict(stage=0, lamps_on=False, T_top_set=0, heaters_on=False, T_wall_set=0, pump_s=0.0)
    return c


def ctrl_ramp(T0, rate1=20.0, T_end=120.0):
    """controlled passive cool-down: lamps and wall heaters follow a falling set-point, then switch off"""
    def c(t, m):
        Ts = T0 - rate1 * t / 3600.0
        on = Ts > T_end
        return dict(stage=1 if on else 3, lamps_on=on, T_top_set=Ts, heaters_on=on, T_wall_set=Ts - 10.0, pump_s=0.0)
    return c


def ctrl_wall_chill(T0, rate1=20.0, T_start=120.0, T_coolant=20.0):
    def c(t, m):
        Ts = T0 - rate1 * t / 3600.0
        if Ts > T_start:
            return dict(stage=1, lamps_on=True, T_top_set=Ts, heaters_on=True, T_wall_set=Ts - 10.0, pump_s=0.0)
        return dict(stage=3, lamps_on=False, T_top_set=0, heaters_on=False, T_wall_set=0, pump_s=0.0,
                    wall_mode="jacket", T_coolant=T_coolant)
    return c


def ctrl_staged(T0, rate1=20.0, T_flow=120.0, soak_min=0.0, rate2=30.0, T_full=70.0, slpm2=8.0,
                full_s=1.0):
    """PROPOSED: stage 1 passive ramp to T_flow; stage 2 gentle flow while the lamps/walls keep ramping;
    stage 3 full flow, heaters off."""
    st = {"t2": None}
    t1_end = (T0 - T_flow) / rate1 * 3600.0 + soak_min * 60.0

    def c(t, m):
        if t < t1_end:
            Ts = max(T_flow, T0 - rate1 * t / 3600.0)
            return dict(stage=1, lamps_on=True, T_top_set=Ts, heaters_on=True, T_wall_set=Ts - 10.0, pump_s=0.0)
        if st["t2"] is None:
            st["t2"] = t
        Ts = T_flow - rate2 * (t - st["t2"]) / 3600.0
        if Ts > T_full:
            return dict(stage=2, lamps_on=True, T_top_set=Ts, heaters_on=True, T_wall_set=Ts - 10.0, pump_s=0.0,
                        mdot_target=slpm2 * 1.204 / 60000.0)
        return dict(stage=3, lamps_on=False, T_top_set=0, heaters_on=False, T_wall_set=0, pump_s=full_s)
    return c


def ctrl_aggressive():
    def c(t, m):
        return dict(stage=3, lamps_on=False, T_top_set=0, heaters_on=False, T_wall_set=0, pump_s=1.0)
    return c


def ctrl_staged2(T0, rate1=20.0, T_flow=120.0, rate2=30.0, T_ramp_end=50.0, slpm2=None, pump_s_max=1.0,
                 T_wall_offset=10.0, start_offset=10.0, soft_start_min=10.0):
    """PROPOSED (final): stage 1 passive ramp (no air) to T_flow; stage 2 FULL available flow while the hood
    lamps hold the top/inlet temperature on a falling ramp (rate2) that starts start_offset above T_flow (the core
    lags the boundaries by about that much), with a soft start of the pump; stage 3 heaters off, full flow."""
    t1_end = max(0.0, (T0 - T_flow) / rate1 * 3600.0) if rate1 > 0 else 0.0
    st = {"t2": None}

    def c(t, m):
        if t < t1_end:
            Ts = T0 - rate1 * t / 3600.0
            return dict(stage=1, lamps_on=True, T_top_set=Ts, heaters_on=True, T_wall_set=Ts - T_wall_offset,
                        pump_s=0.0)
        if st["t2"] is None:
            st["t2"] = t
        tt = t - st["t2"]
        Ts = min(T0, T_flow + start_offset) - rate2 * tt / 3600.0
        s = pump_s_max * min(1.0, max(0.15, tt / (soft_start_min * 60.0))) if soft_start_min > 0 else pump_s_max
        if Ts > T_ramp_end:
            d = dict(stage=2, lamps_on=True, T_top_set=Ts, heaters_on=True, T_wall_set=Ts - T_wall_offset,
                     pump_s=s, pump_s_max=s)
            if slpm2:
                d["mdot_target"] = slpm2 * 1.204 / 60000.0
            return d
        return dict(stage=3, lamps_on=False, T_top_set=0, heaters_on=False, T_wall_set=0, pump_s=pump_s_max)
    return c
