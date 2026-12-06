
### scenario a

| candidate | py3.11 | py3.14 |
|---|---|---|
| baseline | ok(+1t) | ok(+1t) |
| c1_strong | ok(+1t) | ok(+1t) |
| c1_weak | ok(+0t) | ok(+0t) |
| c1_nodiscard | MISSED a | MISSED a |
| c2_0 | ok(+1t) | ok(+1t) |
| c2_1 | ok(+2t) | ok(+2t) |
| c2_3 | ok(+4t) | ok(+4t) |
| c2_10 | ok(+11t) | ok(+11t) |
| c3_del | ok(+1t) | ok(+1t) |
| c3_defer3 | ok(+4t) | ok(+4t) |

### scenario b

| candidate | py3.11 | py3.14 |
|---|---|---|
| baseline | FALSE+ b | FALSE+ b |
| c1_strong | ok(none) | ok(none) |
| c1_weak | ok(none) | ok(none) |
| c1_nodiscard | ok(none) | ok(none) |
| c2_0 | FALSE+ b | FALSE+ b |
| c2_1 | ok(none) | ok(none) |
| c2_3 | ok(none) | ok(none) |
| c2_10 | ok(none) | ok(none) |
| c3_del | ok(none) | ok(none) |
| c3_defer3 | ok(none) | ok(none) |

### scenario c

| candidate | py3.11 | py3.14 |
|---|---|---|
| baseline | FALSE+ c1,c2 | FALSE+ c1,c2 |
| c1_strong | ok(none) | ok(none) |
| c1_weak | ok(none) | ok(none) |
| c1_nodiscard | ok(none) | ok(none) |
| c2_0 | FALSE+ c1,c2 | FALSE+ c1,c2 |
| c2_1 | ok(none) | ok(none) |
| c2_3 | ok(none) | ok(none) |
| c2_10 | ok(none) | ok(none) |
| c3_del | ok(none) | ok(none) |
| c3_defer3 | ok(none) | ok(none) |

### scenario d

| candidate | py3.11 | py3.14 |
|---|---|---|
| baseline | FALSE+ d1,d2 | FALSE+ d1,d2 |
| c1_strong | ok(none) | ok(none) |
| c1_weak | ok(none) | ok(none) |
| c1_nodiscard | ok(none) | ok(none) |
| c2_0 | FALSE+ d1,d2 | FALSE+ d1,d2 |
| c2_1 | ok(none) | ok(none) |
| c2_3 | ok(none) | ok(none) |
| c2_10 | ok(none) | ok(none) |
| c3_del | ok(none) | ok(none) |
| c3_defer3 | ok(none) | ok(none) |

### scenario e

| candidate | py3.11 | py3.14 |
|---|---|---|
| baseline | FALSE+ e | ok(none) |
| c1_strong | ok(none) | ok(none) |
| c1_weak | ok(none) | ok(none) |
| c1_nodiscard | ok(none) | ok(none) |
| c2_0 | FALSE+ e | ok(none) |
| c2_1 | FALSE+ e | ok(none) |
| c2_3 | ok(none) | ok(none) |
| c2_10 | ok(none) | ok(none) |
| c3_del | ok(none) | ok(none) |
| c3_defer3 | ok(none) | ok(none) |

### scenario f

| candidate | py3.11 | py3.14 |
|---|---|---|
| baseline | FALSE+ f1,f2 | FALSE+ f1,f2 |
| c1_strong | ok(none) | ok(none) |
| c1_weak | ok(none) | ok(none) |
| c1_nodiscard | ok(none) | ok(none) |
| c2_0 | FALSE+ f1,f2 | FALSE+ f1,f2 |
| c2_1 | ok(none) | ok(none) |
| c2_3 | ok(none) | ok(none) |
| c2_10 | ok(none) | ok(none) |
| c3_del | ok(none) | ok(none) |
| c3_defer3 | ok(none) | ok(none) |

### scenario g

| candidate | py3.11 | py3.14 |
|---|---|---|
| baseline | FALSE+ g | FALSE+ g |
| c1_strong | ok(none) | ok(none) |
| c1_weak | ok(none) | ok(none) |
| c1_nodiscard | ok(none) | ok(none) |
| c2_0 | FALSE+ g | FALSE+ g |
| c2_1 | FALSE+ g | FALSE+ g |
| c2_3 | FALSE+ g | FALSE+ g |
| c2_10 | ok(none) | ok(none) |
| c3_del | ok(none) | ok(none) |
| c3_defer3 | FALSE+ g | FALSE+ g |

### scenario h

| candidate | py3.11 | py3.14 |
|---|---|---|
| baseline | FALSE+ h1,h2 | FALSE+ h1,h2 |
| c1_strong | ok(none) | ok(none) |
| c1_weak | ok(none) | ok(none) |
| c1_nodiscard | ok(none) | ok(none) |
| c2_0 | FALSE+ h1,h2 | FALSE+ h1,h2 |
| c2_1 | ok(none) | ok(none) |
| c2_3 | ok(none) | ok(none) |
| c2_10 | ok(none) | ok(none) |
| c3_del | ok(none) | ok(none) |
| c3_defer3 | ok(none) | ok(none) |

### scenario i

| candidate | py3.11 | py3.14 |
|---|---|---|
| baseline | ok(+1t) | ok(+1t) |
| c1_strong | ok(+2t) | ok(+2t) |
| c1_weak | ok(+2t) | ok(+2t) |
| c1_nodiscard | MISSED i | MISSED i |
| c2_0 | ok(+1t) | ok(+1t) |
| c2_1 | ok(+2t) | ok(+2t) |
| c2_3 | ok(+4t) | ok(+4t) |
| c2_10 | ok(+11t) | ok(+11t) |
| c3_del | ok(+2t) | ok(+2t) |
| c3_defer3 | ok(+4t) | ok(+4t) |

### scenario j

| candidate | py3.11 | py3.14 |
|---|---|---|
| baseline | FALSE+ j | FALSE+ j |
| c1_strong | ok(none) | ok(none) |
| c1_weak | ok(none) | ok(none) |
| c1_nodiscard | ok(none) | ok(none) |
| c2_0 | FALSE+ j | FALSE+ j |
| c2_1 | FALSE+ j | FALSE+ j |
| c2_3 | ok(none) | ok(none) |
| c2_10 | ok(none) | ok(none) |
| c3_del | ok(none) | ok(none) |
| c3_defer3 | ok(none) | ok(none) |

### scenario k

| candidate | py3.11 | py3.14 |
|---|---|---|
| baseline | ok(+1t) | ok(+1t) |
| c1_strong | gc-only(+34t) | gc-only(+34t) |
| c1_weak | gc-only(+34t) | gc-only(+34t) |
| c1_nodiscard | MISSED k | MISSED k |
| c2_0 | ok(+1t) | ok(+1t) |
| c2_1 | ok(+2t) | ok(+2t) |
| c2_3 | ok(+4t) | ok(+4t) |
| c2_10 | ok(+11t) | ok(+11t) |
| c3_del | gc-only(+34t) | gc-only(+34t) |
| c3_defer3 | ok(+4t) | ok(+4t) |

### scenario k_auto

| candidate | py3.11 | py3.14 |
|---|---|---|
| baseline | ok(+1t) | ok(+1t) |
| c1_strong | ok(+1t) | ok(+8t) |
| c1_weak | ok(+1t) | ok(+8t) |
| c1_nodiscard | MISSED k | MISSED k |
| c2_0 | ok(+1t) | ok(+1t) |
| c2_1 | ok(+2t) | ok(+2t) |
| c2_3 | ok(+4t) | ok(+4t) |
| c2_10 | ok(+11t) | ok(+11t) |
| c3_del | ok(+1t) | ok(+8t) |
| c3_defer3 | ok(+4t) | ok(+4t) |

### scenario l

| candidate | py3.11 | py3.14 |
|---|---|---|
| baseline | ok(+1t) | ok(+1t) |
| c1_strong | ok(+9t) | ok(+9t) |
| c1_weak | ok(+9t) | ok(+9t) |
| c1_nodiscard | MISSED l | MISSED l |
| c2_0 | ok(+1t) | ok(+1t) |
| c2_1 | ok(+2t) | ok(+2t) |
| c2_3 | ok(+4t) | ok(+4t) |
| c2_10 | ok(+11t) | ok(+11t) |
| c3_del | ok(+9t) | ok(+9t) |
| c3_defer3 | ok(+4t) | ok(+4t) |
