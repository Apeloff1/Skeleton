"""Small flat-shaded meshes shared by Tides' perspective and Godot renderers."""
from __future__ import annotations

from math import cos, sin, tau


def _shade(hex_color, light):
    return "".join(f"{min(255, round(int(hex_color[i:i+2],16) * light)):02x}" for i in (0, 2, 4))


def build_models(game, scene):
    # Coordinates in metres. Both renderers look into positive course Z.
    result = {}
    mesh = []
    color = game["sail"]

    def tri(c, a, b, d):
        mesh.append([c, *[[round(n, 3) for n in v] for v in (a, b, d)]])

    def strip(low, high, c):
        for i in range(len(low)):
            j = (i + 1) % len(low)
            side = _shade(c, (.72, .84, .92, 1, 1.05, .96, .82, .74)[i % 8])
            tri(side, low[i], low[j], high[j])
            tri(side, low[i], high[j], high[i])

    def cone(x, y, z, bottom, top, height, c, sides=7):
        def ring(r, level):
            return [(x + cos(i*tau/sides) * r, level, z + sin(i*tau/sides) * r) for i in range(sides)]
        up = ring(top, y+height)
        strip(ring(bottom, y), up, c)
        for i in range(1, sides-1):
            tri(c, up[0], up[i], up[i+1])

    def hull(offset, half):
        def rim(y, w):
            return [(offset + w * px, y + rise, pz) for px, pz, rise in (
                (-.83, -1.72, 0), (-1, -.52, .04), (-.78, 1.2, .13), (0, 2.68, .39),
                (.78, 1.2, .13), (1, -.52, .04), (.83, -1.72, 0))]
        strip(rim(-.1, half*.73), rim(.3, half), "193852")
        strip(rim(.3, half), rim(.46, half), color)
        edge = rim(.59, half*1.02)
        strip(rim(.46, half), edge, "fff5d8")
        for i in range(1, len(edge)-1):
            tri("c67e4a", edge[0], edge[i], edge[i+1])

    boat = game["settings"]["hull"]
    if boat == "catamaran":
        hull(-.91, .34)
        hull(.91, .34)
        tri("edd3a0", (-1,.62,-1.4), (1,.62,-1.4), (1,.66,1.2))
        tri("edd3a0", (-1,.62,-1.4), (1,.66,1.2), (-1,.66,1.2))
    else:
        hull(0, .91 if boat == "cutter" else .78)
    rig = [(v.x, v.z, v.y) for v in scene.geometry_vertices]
    for a, b, c in scene.geometry_triangles:
        tri("443951", rig[a], rig[b], rig[c])
    # Curved panels, reefing stripes and a pennant above the yard.
    for side, height, width in ((-1, 3.58, 2.23), (1, 2.94, 1.46)):
        def cloth(t, u):
            return (side * (.08 + (1-t) * u * width), 1.03 + t*height + u*(1-t)*.27,
                    (1-t) * (sin(u*3.14)*.49 + u*side*.48))
        for k, c in enumerate([color, "fff6d8", color, color, "fff6d8", color]):
            for j in range(3):
                lo, hi, left, right = k/6, (k+1)/6, j/3, (j+1)/3
                c2 = _shade(c, [1, .94, .8][j] if side < 0 else [.77, .87, .98][j])
                tri(c2, cloth(lo, left), cloth(lo, right), cloth(hi, right))
                tri(c2, cloth(lo, left), cloth(hi, right), cloth(hi, left))
    tri(color, (0,5.08,0), (0,4.7,0), (1.12,4.88,.19))
    cone(0,.56,-.98,.27,.22,.48,"f99837")
    cone(0,1.04,-.98,.2,.21,.27,"142f3f")
    cone(0,1.26,-.98,.245,.11,.16,"fbd06a")
    result["boat"] = mesh

    for name, flag in [("left", "ff6347"), ("right", "43ebb7")]:
        mesh = []
        cone(0,-.22,0,.86,.54,.93,flag)
        cone(0,.71,0,.55,.33,.62,"fff3cd")
        cone(0,1.33,0,.34,.16,.54,flag)
        cone(0,1.87,0,.07,.07,1.39,"1f3456",4)
        tri(flag,(0,3.25,0),(0,2.58,0),(1.23 if name=="left" else -1.23,2.92,0))
        cone(0,3.26,0,.18,.14,.2,"fff6b8")
        result[name] = mesh
    mesh = []
    cone(0,0,0,1.05,.95,.47,"fc6327")
    cone(0,.47,0,.92,.48,.26,"ffcc51")
    cone(0,.73,0,.2,.2,.66,"442c55")
    cone(0,1.39,0,.26,.18,.23,"ffcb52")
    result["raft"] = mesh
    coast = game["settings"]["coast"]
    for k in range(3):
        mesh = []
        radius = (9, 10, 8)[k]
        cone(0,-1,0,radius+1,radius,1.38,"fbd9a0" if coast=="atoll" else "566780")
        cone(0,.38,0,radius,radius*.72,1.38,"459573" if coast!="volcanic" else "764b5c")
        if coast == "atoll":
            for x in (-4, 1, 3):
                h = 4 + (x+k) % 4
                cone(x,1.6,x,.32,.15,h,"936858",5)
                for i in range(7):
                    a = i*tau/7
                    tri("4cb670" if i % 2 else "258568", (x,1.6+h,x),
                        (x+4*cos(a),.7+h,x+4*sin(a)), (x+1.8*cos(a+.55),2.65+h,x+1.8*sin(a+.55)))
        else:
            height = (9, 16, 6)[k]
            cone(0,1.76,0,radius*.72,2,height,"485376" if coast=="fjord" else "533952")
            cone(0,1.76+height,0,2,.23 if coast=="fjord" else 1.73,3,
                 "e9effa" if coast=="fjord" else "ff6738")
            for x in (-7, -5, 4, 6):
                cone(x,.6,-3,2,0,5+(x+k)%5,"1e5354" if coast=="fjord" else "403352",5)
        result[f"land{k}"] = mesh
    return result
