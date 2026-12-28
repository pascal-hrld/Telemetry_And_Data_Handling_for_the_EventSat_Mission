"""
Telemetry sampling optimiser
============================

Finds the sampling period T_i of every telemetry struct such that the weekly
data volume fits into the net downlink volume and the "utility" of the
telemetry is as large as possible.

Model (all vectors, n = number of structs)
------------------------------------------
    f   = 1/T                      sampling rates [1/s]   (decision variable)
    a_i = (s_i + o_msg) * H        bytes per horizon H per unit rate  [B*s]
    V   = a^T f                    stored/downlinked volume per horizon [B]
    C   = n_pass * t_eff * R_air/8 * (1 - overhead) * (1 - reserve)   [B]

    maximise   U(f) = w^T log(f)             (weighted proportional fairness)
    subject to a^T f <= C                    (downlink capacity)
               f_min <= f <= f_max           (1/T_max <= f <= 1/T_min)

Why this form?
    * In f the problem is convex: concave objective, one linear inequality,
      box bounds. Every local optimum is the global one.
    * The constraint is linear in f (but not in T = 1/f), so working with
      rates is what makes the algebra clean.
    * The log utility gives diminishing returns: halving a period is worth
      the same for every struct, weighted by w_i.

Solution by Lagrange multipliers / KKT (method "kkt", exact)
-----------------------------------------------------------
    L(f, lam) = w^T log f - lam (a^T f - C)
    stationarity   w_i / f_i = lam * a_i   ->   f_i = w_i / (lam * a_i)
    with the box bounds: f_i = clip(w_i / (lam * a_i), lo_i, hi_i)
    The volume a^T f(lam) falls monotonically with lam, so lam is found by
    bisection ("water filling"). If a^T hi <= C the constraint is inactive
    and lam = 0 (everything runs at the fastest rate).
    Interpretation: rate ~ weight / size, i.e. big structs are sampled less
    often. lam is the shadow price: the utility gained per extra byte of
    capacity (print "dU/dC").

Method "slsqp" solves the same problem numerically with scipy (SQP) and is
used as an independent check.

Optional grouping: structs that must share one sampling time (e.g. one
telemetry instance) are tied with an assignment matrix G (n x m), f = G f_g.
The reduced problem has a_g = G^T a, w_g = G^T w.

Finally the periods are rounded UP to a multiple of the base tick (default
30 s), which can only reduce the volume, so feasibility is preserved.

Usage:  python telemetry_optimizer.py [--method kkt|slsqp] [--group]
                                      [--n-pass 20] [--t-eff 240] ...
"""
from __future__ import annotations

import argparse
import math
from dataclasses import dataclass

import numpy as np


# ----------------------------------------------------------------------------
# Inputs
# ----------------------------------------------------------------------------
@dataclass
class Link:
    """Downlink assumptions. Capacity is per horizon (default one week)."""
    n_pass: float = 20.0         # passes per horizon
    t_eff: float = 240.0         # effective contact time per pass [s]
    rate_air: float = 19200.0    # air rate [bit/s]
    overhead: float = 0.20       # link-layer coding / framing overhead
    reserve: float = 0.0         # share of the capacity kept for payload etc.
    horizon: float = 7 * 86400.0  # [s]

    @property
    def capacity(self) -> float:
        """Net downlink volume per horizon [B]."""
        return (self.n_pass * self.t_eff * self.rate_air / 8.0
                * (1.0 - self.overhead) * (1.0 - self.reserve))


@dataclass
class Item:
    """One telemetry struct / interface method."""
    name: str
    size: float                  # payload size [B]
    weight: float = 1.0          # importance w_i (relative, > 0)
    t_min: float = 30.0          # fastest allowed period [s]
    t_max: float = 3600.0        # slowest allowed period [s]
    group: str | None = None     # items with the same group share one period


class Infeasible(Exception):
    pass


# ----------------------------------------------------------------------------
# Problem assembly (vectors and matrices)
# ----------------------------------------------------------------------------
@dataclass
class Problem:
    items: list
    a: np.ndarray      # (n,) bytes per horizon per unit rate
    w: np.ndarray      # (n,)
    lo: np.ndarray     # (n,) minimum rate 1/t_max
    hi: np.ndarray     # (n,) maximum rate 1/t_min
    G: np.ndarray      # (n, m) assignment matrix, f = G @ f_g
    A: np.ndarray      # (m,) reduced a
    W: np.ndarray      # (m,) reduced w
    LO: np.ndarray     # (m,)
    HI: np.ndarray     # (m,)
    C: float
    o_msg: float
    H: float
    gnames: list       # (m,) label of every group (for plots)


def build_problem(items: list, link: Link, o_msg: float = 16.0) -> Problem:
    n = len(items)
    s = np.array([it.size for it in items], float)
    w = np.array([it.weight for it in items], float)
    lo = 1.0 / np.array([it.t_max for it in items], float)
    hi = 1.0 / np.array([it.t_min for it in items], float)
    if np.any(w <= 0) or np.any(lo > hi):
        raise ValueError("weights must be > 0 and t_min <= t_max")
    a = (s + o_msg) * link.horizon

    # assignment matrix: ungrouped items form their own group
    keys = [it.group if it.group else f"__item{i}" for i, it in enumerate(items)]
    uniq = list(dict.fromkeys(keys))
    label = {}
    for it, k in zip(items, keys):
        label.setdefault(k, it.group if it.group else it.name)
    gnames = [label[k] for k in uniq]
    G = np.zeros((n, len(uniq)))
    for i, k in enumerate(keys):
        G[i, uniq.index(k)] = 1.0

    A = G.T @ a
    W = G.T @ w
    # a group can only run as fast as its slowest-capable member allows
    LO = np.array([lo[G[:, g] > 0].max() for g in range(len(uniq))])
    HI = np.array([hi[G[:, g] > 0].min() for g in range(len(uniq))])
    if np.any(LO > HI):
        raise ValueError("group with incompatible period limits")
    return Problem(items, a, w, lo, hi, G, A, W, LO, HI, link.capacity, o_msg,
                   link.horizon, gnames)


# ----------------------------------------------------------------------------
# Solvers
# ----------------------------------------------------------------------------
def solve_kkt(A, W, lo, hi, C, iters: int = 300):
    """Exact KKT / water-filling solution of  max W^T log f, A^T f <= C, box."""
    if A @ lo > C * (1 + 1e-12):
        raise Infeasible(f"even the slowest allowed rates need {A @ lo:.0f} B "
                         f"> capacity {C:.0f} B")
    if A @ hi <= C:
        return hi.copy(), 0.0                     # constraint inactive

    def rates(lam):
        return np.clip(W / (lam * A), lo, hi)

    a_, b_ = math.log(np.min(W / (A * hi))), math.log(np.max(W / (A * lo)))
    for _ in range(iters):                        # bisection on log(lam)
        m = 0.5 * (a_ + b_)
        if A @ rates(math.exp(m)) > C:
            a_ = m
        else:
            b_ = m
    lam = math.exp(b_)
    return rates(lam), lam


def solve_slsqp(A, W, lo, hi, C, history=None):
    """Same problem with scipy's SQP (SLSQP), as an independent check.

    If a list is passed as `history`, every iterate (in rates f) is appended.
    """
    from scipy.optimize import minimize

    sc = hi                                       # scale x = f / hi in (0, 1]
    x0 = lo / sc                                  # feasible start (all slowest)
    hist = history if history is not None else []
    hist.append(x0 * sc)
    res = minimize(
        lambda x: -(W @ np.log(x)),
        x0,
        jac=lambda x: -W / x,
        bounds=list(zip(lo / sc, np.ones_like(sc))),
        constraints=[{"type": "ineq",
                      "fun": lambda x: 1.0 - (A * sc) @ x / C,
                      "jac": lambda x: -(A * sc) / C}],
        method="SLSQP",
        callback=lambda xk: hist.append(np.array(xk) * sc),
        options={"maxiter": 500, "ftol": 1e-10},
    )
    x = np.clip(res.x, lo / sc, 1.0)
    feasible = (A * sc) @ x <= C * (1 + 1e-6)
    if not res.success:
        # "Positive directional derivative for linesearch" and similar exits
        # mean the iterate sits at the optimum within floating-point accuracy.
        # Accept it if it is feasible, otherwise report the failure.
        if not (np.all(np.isfinite(x)) and feasible):
            raise RuntimeError(f"SLSQP failed: {res.message}")
        import warnings
        warnings.warn(f"SLSQP stopped early ({res.message}); "
                      f"feasible iterate accepted.")
    if history is not None and not np.allclose(hist[-1], x * sc):
        hist.append(x * sc)
    return x * sc


def quantise(T, tick, t_max):
    """Round periods UP to a multiple of tick (volume can only go down)."""
    Tq = np.ceil(T / tick - 1e-9) * tick
    return np.minimum(Tq, np.floor(t_max / tick + 1e-9) * tick)


# ----------------------------------------------------------------------------
# Top level
# ----------------------------------------------------------------------------
def optimise(items, link: Link, o_msg=16.0, method="kkt", tick=30.0):
    P = build_problem(items, link, o_msg)
    if method == "kkt":
        fg, lam = solve_kkt(P.A, P.W, P.LO, P.HI, P.C)
    elif method == "slsqp":
        fg = solve_slsqp(P.A, P.W, P.LO, P.HI, P.C)
        lam = float("nan")
    else:
        raise ValueError(method)

    f = P.G @ fg                                  # back to item space
    T_cont = 1.0 / f
    T = quantise(T_cont, tick, 1.0 / P.lo)
    f_q = 1.0 / T
    return P, dict(f=f, lam=lam, T_cont=T_cont, T=T,
                   fg=fg, fgq=(P.G.T @ f_q) / P.G.sum(0),
                   V_cont=P.a @ f, V=P.a @ f_q,
                   U_cont=P.w @ np.log(f), U=P.w @ np.log(f_q))


def report(P: Problem, r: dict, link: Link):
    n = len(P.items)
    H = P.H
    msgs = H / r["T"]
    vol = P.a / r["T"]
    print(f"Capacity C            : {P.C / 1e6:8.3f} MB per horizon "
          f"({link.n_pass:g} passes x {link.t_eff:g} s x {link.rate_air:g} bit/s, "
          f"{link.overhead:.0%} overhead, {link.reserve:.0%} reserved)")
    print(f"Demand, all at t_min  : {P.a @ P.hi / 1e6:8.3f} MB  "
          f"({P.a @ P.hi / P.C:.0%} of capacity)")
    print(f"Minimum possible      : {P.A @ P.LO / 1e6:8.3f} MB  (all at t_max)")
    print(f"Optimum (continuous)  : {r['V_cont'] / 1e6:8.3f} MB   U = {r['U_cont']:.4f}")
    print(f"Optimum (quantised)   : {r['V'] / 1e6:8.3f} MB   U = {r['U']:.4f}   "
          f"-> {r['V'] / P.C:.1%} of capacity")
    if not math.isnan(r["lam"]):
        print(f"Shadow price dU/dC    : {r['lam'] * 1e3:.3e} per kB of extra capacity"
              f"  (lam = 0: constraint inactive)")
    print()
    print(f"{'#':>2} {'struct':<38}{'size[B]':>8}{'w':>5}{'T[s]':>8}{'T_cont':>9}"
          f"{'msgs/h':>9}{'MB/week':>9}{'share':>7}")
    for i, it in enumerate(P.items):
        print(f"{i:>2} {it.name:<38}{it.size:>8.0f}{it.weight:>5.1f}{r['T'][i]:>8.0f}"
              f"{r['T_cont'][i]:>9.1f}{msgs[i] * 3600 / H:>9.1f}{vol[i] / 1e6:>9.3f}"
              f"{vol[i] / r['V']:>7.1%}")
    print(f"{'':>2} {'total':<38}{'':>8}{'':>5}{'':>8}{'':>9}{'':>9}"
          f"{r['V'] / 1e6:>9.3f}{1:>7.0%}")


# ----------------------------------------------------------------------------
# Example: configuration of Table 3.9 (weights are PLACEHOLDERS, set your own)
# ----------------------------------------------------------------------------
def example_items(group_by_instance: bool, t_min=30.0, t_max=3600.0):
    # (name, size [B], weight, instance)
    raw = [
        ("attribute_1", 11, 3, 0), 
        ("attribute_2", 44, 3, 0), 
        ("attribute_3", 36, 2, 0),
        ("attribute_4", 144, 1, 0), 
        ("attribute_5", 76, 1, 0),
        ("attribute_6", 72, 3, 0), 
        ("attribute_7", 8, 2, 0),
        ("attribute_8", 16, 2, 0),
        ("attribute_9", 6, 3, 0), 
        ("attribute_10", 1, 3, 0),
        ("attribute_11", 25, 1, 1), 
        ("attribute_12", 24, 2, 1), 
        ("attribute_13", 22, 1, 1),
        ("attribute_14", 24, 1, 1), 
        ("attribute_15", 48, 1, 1),
        ("attribute_16", 48, 1, 1),
        ("attribute_17", 24, 1, 1), 
        ("attribute_18", 24, 1, 1),
        ("attribute_20", 33, 2, 1), 
        ("attribute_21", 40, 2, 1),
        ("attribute_22", 25, 1, 2), 
        ("attribute_23", 34, 1, 2),
        ("attribute_24", 28, 1, 2), 
        ("attribute_25", 221, 1, 2),
        ("attribute_26", 96, 1, 2), 
        ("attribute_27", 64, 1, 2),
        ("attribute_28", 27, 1, 2), 
        ("attribute_29", 115, 1, 2),
        ("attribute_30", 80, 1, 2), 
        ("attribute_31", 2, 1, 2),
    ]
    return [Item(n, s, w, t_min, t_max, f"inst{k}" if group_by_instance else None)
            for n, s, w, k in raw]


def plot_optimisation(P: Problem, r: dict, pair=None,
                      save="optimisation.png", show=False):
    """Plot the optimisation on a 2-variable slice (2D contour + 3D surface).

    Two groups (default: the two with the largest data volume) are shown, all
    other groups are fixed at their optimum. Because the objective is
    separable and the constraint is shared, the optimum of this slice is the
    projection of the full optimum.

    Left   : contours of the utility, infeasible region (grey), the capacity
             line a^T f = C, the SQP iterates (solid) and the KKT / water-filling
             path f(lambda) for decreasing lambda (dashed).
    Middle : the same as a 3D surface, utility on the z-axis.
    Right  : utility and used capacity over the SQP iterations.
    Axes are in samples per hour (= 3600 / T[s]).
    """
    import matplotlib
    if not show:
        matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    m = len(P.A)
    if m < 2:
        raise ValueError("need at least two groups for a plot")
    fg, fgq = r["fg"], r["fgq"]
    if pair is None:
        pair = tuple(int(k) for k in np.argsort(P.A * fg)[::-1][:2])
    i, j = pair
    rest = [k for k in range(m) if k not in pair]
    Cs = P.C - float(P.A[rest] @ fg[rest])         # capacity left for the pair
    Ai, Aj, Wi, Wj = P.A[i], P.A[j], P.W[i], P.W[j]
    loi, loj, hii, hij = P.LO[i], P.LO[j], P.HI[i], P.HI[j]
    names = [P.gnames[i], P.gnames[j]]
    s = 3600.0                                     # 1/s -> samples per hour

    def U(x, y):
        return Wi * np.log(x) + Wj * np.log(y)

    # --- SQP iterates on the slice ------------------------------------------
    hist = []
    solve_slsqp(np.array([Ai, Aj]), np.array([Wi, Wj]),
                np.array([loi, loj]), np.array([hii, hij]), Cs, history=hist)
    path = np.array(hist)

    # --- KKT path f(lambda): lambda from "everything slowest" down to lambda* -
    lam = r["lam"]
    if not np.isfinite(lam):
        inner = (fg > P.LO * 1.001) & (fg < P.HI * 0.999)
        lam = float(np.mean(P.W[inner] / (P.A[inner] * fg[inner]))) if inner.any() else 0.0
    kkt = None
    if lam > 0:
        lam0 = max(Wi / (Ai * loi), Wj / (Aj * loj)) * 1.5
        lams = np.geomspace(max(lam0, lam), lam, 200)
        kkt = np.array([[np.clip(Wi / (l * Ai), loi, hii),
                         np.clip(Wj / (l * Aj), loj, hij)] for l in lams])

    # --- grid ---------------------------------------------------------------
    xi = np.linspace(loi, hii, 240)
    xj = np.linspace(loj, hij, 240)
    X, Y = np.meshgrid(xi, xj)
    Z = U(X, Y)
    feas = Ai * X + Aj * Y <= Cs
    ys = (Cs - Ai * xi) / Aj                       # capacity line f_j(f_i)
    ok = (ys >= loj) & (ys <= hij)

    opt = np.array([fg[i], fg[j]])
    rnd = np.array([fgq[i], fgq[j]])
    c_path, c_kkt, c_opt = "#d62728", "#1f77b4", "#2ca02c"

    fig = plt.figure(figsize=(18, 5.6))
    ax1 = fig.add_subplot(1, 3, 1)
    ax2 = fig.add_subplot(1, 3, 2, projection="3d")
    ax3 = fig.add_subplot(1, 3, 3)

    # ---- 2D ----------------------------------------------------------------
    cf = ax1.contourf(X * s, Y * s, Z, levels=24, cmap="viridis", alpha=0.85)
    ax1.contour(X * s, Y * s, Z, levels=24, colors="k", linewidths=0.25, alpha=0.5)
    ax1.contourf(X * s, Y * s, feas.astype(float), levels=[-0.5, 0.5],
                 colors=["white"], alpha=0.65)
    if ok.any():
        ax1.plot(xi[ok] * s, ys[ok] * s, "w-", lw=3.5)
        ax1.plot(xi[ok] * s, ys[ok] * s, "k-", lw=1.5, label=r"capacity  $a^\top f = C$")
    if kkt is not None:
        ax1.plot(kkt[:, 0] * s, kkt[:, 1] * s, "--", color=c_kkt, lw=2,
                 label=r"KKT path $f(\lambda)$, $\lambda\downarrow$")
    ax1.plot(path[:, 0] * s, path[:, 1] * s, "o-", color=c_path, ms=5, lw=1.8,
             label=f"SQP iterates ({len(path) - 1})")
    ax1.plot(*(path[0] * s), "s", color=c_path, ms=9, mec="k", label="start (all slowest)")
    ax1.plot(*(opt * s), "*", color=c_opt, ms=20, mec="k", label="optimum")
    ax1.plot(*(rnd * s), "D", color="orange", ms=8, mec="k", label="rounded to grid")
    ax1.set_xlim(loi * s, hii * s)
    ax1.set_ylim(loj * s, hij * s)
    ax1.set_xlabel(f"{names[0]}  [samples/h]")
    ax1.set_ylabel(f"{names[1]}  [samples/h]")
    ax1.set_title("2D: utility contours, white = infeasible")
    ax1.legend(loc="upper right", fontsize=8, framealpha=0.9)
    fig.colorbar(cf, ax=ax1, label=r"utility $w^\top \ln f$ (slice)", fraction=0.046, pad=0.04)

    # ---- 3D ----------------------------------------------------------------
    ax2.plot_surface(X * s, Y * s, np.where(feas, Z, np.nan), cmap="viridis",
                     alpha=0.85, linewidth=0, antialiased=True, rstride=4, cstride=4)
    ax2.plot_surface(X * s, Y * s, np.where(~feas, Z, np.nan), color="0.7",
                     alpha=0.18, linewidth=0, rstride=6, cstride=6)
    if ok.any():
        ax2.plot(xi[ok] * s, ys[ok] * s, U(xi[ok], ys[ok]), "k-", lw=2.5,
                 label="capacity line")
    if kkt is not None:
        ax2.plot(kkt[:, 0] * s, kkt[:, 1] * s, U(kkt[:, 0], kkt[:, 1]), "--",
                 color=c_kkt, lw=2, label="KKT path")
    ax2.plot(path[:, 0] * s, path[:, 1] * s, U(path[:, 0], path[:, 1]), "o-",
             color=c_path, ms=4, lw=2, label="SQP iterates")
    ax2.scatter(*(opt * s), U(*opt), marker="*", s=300, color=c_opt,
                edgecolor="k", zorder=10, label="optimum")
    ax2.set_xlabel(f"{names[0]} [1/h]")
    ax2.set_ylabel(f"{names[1]} [1/h]")
    ax2.set_zlabel("utility")
    ax2.view_init(elev=27, azim=-125)
    ax2.set_title("3D: climb along the surface to the capacity line")
    ax2.legend(loc="upper left", fontsize=8)

    # ---- convergence --------------------------------------------------------
    it = np.arange(len(path))
    Uk = U(path[:, 0], path[:, 1])
    Vk = (Ai * path[:, 0] + Aj * path[:, 1]) / Cs
    ax3.plot(it, Uk, "o-", color=c_path, label="utility")
    ax3.axhline(U(*opt), color=c_path, ls=":", lw=1)
    ax3.set_xlabel("SQP iteration")
    ax3.set_ylabel("utility (slice)", color=c_path)
    ax3b = ax3.twinx()
    ax3b.plot(it, Vk, "s-", color="#444444", label="used capacity")
    ax3b.axhline(1.0, color="#444444", ls=":", lw=1)
    ax3b.set_ylabel(r"$a^\top f\,/\,C$  (1 = capacity used up)")
    ax3.set_title("Convergence")
    ax3.grid(alpha=0.3)

    other = (f"; {len(rest)} other group(s) fixed at their optimum" if rest else "")
    fig.suptitle(
        f"Telemetry sampling optimisation: {names[0]} T = {1 / fg[i]:.0f} s, "
        f"{names[1]} T = {1 / fg[j]:.0f} s (C = {P.C / 1e6:.2f} MB/week{other})",
        fontsize=12)
    fig.tight_layout()
    fig.savefig(save, dpi=150, bbox_inches="tight")
    if show:
        plt.show()
    plt.close(fig)
    return save


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--method", choices=["kkt", "slsqp"], default="kkt")
    ap.add_argument("--group", action="store_true",
                    help="structs of one telemetry instance share one period")
    ap.add_argument("--n-pass", type=float, default=20.0, help="passes per week")
    ap.add_argument("--t-eff", type=float, default=240.0, help="effective s per pass")
    ap.add_argument("--rate", type=float, default=19200.0, help="air rate [bit/s]")
    ap.add_argument("--overhead", type=float, default=0.20, help="link overhead")
    ap.add_argument("--reserve", type=float, default=0.0,
                    help="share of capacity kept for payload / other data")
    ap.add_argument("--o-msg", type=float, default=16.0, help="bytes per message")
    ap.add_argument("--tick", type=float, default=30.0, help="period grid [s]")
    ap.add_argument("--plot", action="store_true", help="save the optimisation plot")
    ap.add_argument("--plot-file", default="optimisation.png")
    ap.add_argument("--pair", type=int, nargs=2, metavar=("I", "J"),
                    help="indices of the two groups to plot (default: largest volumes)")
    ap.add_argument("--show", action="store_true", help="open an interactive window")
    args = ap.parse_args()

    link = Link(args.n_pass, args.t_eff, args.rate, args.overhead, args.reserve)
    items = example_items(args.group)
    try:
        P, r = optimise(items, link, args.o_msg, args.method, args.tick)
    except Infeasible as e:
        raise SystemExit(f"INFEASIBLE: {e}\n-> raise t_max, drop structs, "
                         f"or increase contact time / rate.")
    report(P, r, link)

    if args.plot or args.show:
        out = plot_optimisation(P, r, tuple(args.pair) if args.pair else None,
                                args.plot_file, args.show)
        print(f"\nPlot saved to {out}")

    if args.method == "kkt":                      # cross-check against SQP
        try:
            fg = solve_slsqp(P.A, P.W, P.LO, P.HI, P.C)
            dev = np.max(np.abs(fg - np.linalg.lstsq(P.G, r["f"], rcond=None)[0])
                         / np.maximum(fg, 1e-30))
            print(f"\nSLSQP cross-check: max relative deviation of rates = {dev:.2e}")
        except ImportError:
            print("\n(scipy not installed, SLSQP cross-check skipped)")
        except RuntimeError as e:
            print(f"\n(SLSQP cross-check skipped: {e})")


if __name__ == "__main__":
    main()
