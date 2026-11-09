# PostgreSQL isolation: inventory, enforcement research and proposed allow/deny matrix

Todoist `6hCcMgW46Q7Vg6C7` (parent) and subtasks 1-3. Observed **2026-11-08**, read-only: `kubectl get/describe`,
one read-only `psql`. No policy, firewall, CNI, restart or cutover was touched, and none is authorized.
Step 4 (live reachability/enforcement testing) and everything after it are NOT done here.

## 1. Inventory (Isolation 1)

**Cluster.** k3s v1.36.2, two nodes: `k3s-control-plane` (192.168.4.63, amd64, Ubuntu 26.04) and `k3` (192.168.4.66,
arm64 worker). Everything in namespace `default` (the `futbol` namespace no longer exists). Pod network 10.42.0.0/16.
There are **no NetworkPolicy objects**, and no Cilium/Calico CRDs.

**CNI.** Node annotations show `flannel.alpha.coreos.com/backend-type: vxlan` and `k3s.io/node-args: ["server"]`:
default flags, no `--flannel-backend=none`, no `--disable-network-policy`. `kube-system` has no CNI or policy pods
(coredns, local-path, metrics-server, traefik, sealed-secrets, promtail only): flannel and any policy controller are
embedded in the k3s process.

**PostgreSQL is not in the cluster.** It runs in a Proxmox LXC at **192.168.4.210:5432** (CLAUDE.md), with
`listen_addresses = *` and TLS on. The Mac (192.168.4.56) connects to it directly as the owner role `futbol`, so it
is reachable from the LAN, not only from pods.

**Actual paths (from the workload specs; secrets not read):**

| Client | Where | Reaches | As |
|---|---|---|---|
| 9 CronJobs (auto-slate/grade, nightly-refresh x2, odds x2, live-winprob, props-final-pass, pipeline-health) | pods on control-plane | `futbol-pgbouncer-svc:6432` | `futbol_canary` (pinned by pgbouncer to the real RW role) |
| futbol-api | pod | `futbol-pgbouncer-svc:6432`, db `futbol_ro` | `futbol_ro_canary` (pinned to the RO role) |
| futbol-web | pod | no database env at all | n/a |
| futbol-pgbouncer | pod on control-plane | 192.168.4.210:5432 | the real RW and RO roles |
| nightly backup | docker-host 192.168.4.20 | 192.168.4.210:5432 | `futbol_backup` (`pg_read_all_data`) |
| admin / migrations | Mac 192.168.4.56 (and docker-host) | 192.168.4.210:5432 | `futbol` (owner) |

Also seen: `futbol-web-svc` and `futbol-api-metrics-svc` are NodePorts (30372, 30800) on the node IPs; about 30 stale
`Error` pods from failed CronJob runs 22-81 days old remain in `default` (harmless; worth a history-limit review).

## 2. What enforces what (Isolation 2)

1. **The premise in the old ticket is wrong for k3s.** It said Flannel does not enforce NetworkPolicy so a policy
   would have "zero actual effect". Flannel alone does not, but **K3s embeds a network policy controller (kube-router's
   netpol library) that is on by default** and is turned off only with `--disable-network-policy`
   ([K3s networking services](https://docs.k3s.io/networking/networking-services)). This cluster's node args show no
   such flag, so native NetworkPolicy **probably is enforced already**. That is documentation plus node args, not a test:
   it is UNVERIFIED until step 4 (or an `iptables-save | grep KUBE-NWPLCY` on a node, which needs host access I do not
   have: ssh to the nodes is not set up from the Mac).
2. **A CNI swap is therefore probably not needed for in-cluster policy.** Cilium (the approach the 2026-11-05 audit
   records as preferred and staged) remains an option for other reasons (L7, observability), but it should be chosen on
   those merits, not because Flannel cannot enforce.
3. **NetworkPolicy cannot protect this database either way.** Postgres is outside the pod network. A Kubernetes policy
   governs traffic into and out of pods only. It can restrict which pods may open connections to 192.168.4.210:5432
   (an **egress** policy on pods, using an `ipBlock`), but it cannot stop another LAN machine or the Mac from connecting.
   Controlling who can reach the database port is a job for the LXC side: `pg_hba.conf` (I cannot read it: the
   role lacks permission on `pg_hba_file_rules`), the Proxmox firewall for that container, or iptables inside it.
4. Disabling the embedded controller later does not remove its iptables rules; those stay until `k3s-killall.sh` or a
   manual cleanup on every node (K3s docs). Relevant to any rollback plan.

## 3. Proposed allow/deny matrix (Isolation 3) - a proposal, nothing enforced

Layer A, **in-cluster** (NetworkPolicy; pod labels to be confirmed):

| From | To | Verdict |
|---|---|---|
| CronJob pods, futbol-api | pgbouncer :6432 | ALLOW |
| futbol-web, traefik, any other pod | pgbouncer :6432 | DENY |
| pgbouncer | 192.168.4.210 :5432 | ALLOW |
| any other pod | 192.168.4.210 :5432 | DENY (egress) |
| all pods | kube-dns :53 | ALLOW (must not break name resolution) |
| CronJob pods | API-Football, Understat, etc. (external HTTPS) | ALLOW (an egress default-deny would break ingestion; scope it) |

Layer B, **LXC-side** (not in Kubernetes; needs your hands or host access):

| From | To :5432 | Verdict |
|---|---|---|
| node IPs 192.168.4.63 / .66 (pgbouncer egress, SNAT) | allow | ALLOW |
| docker-host 192.168.4.20 | allow | ALLOW (backup) |
| Mac 192.168.4.56 | allow | ALLOW (admin) |
| rest of the LAN | | DENY |

Role separation already limits blast radius (RO role scoped to ~15 objects, backup role read-only), but the owner
role `futbol` is the credential on the Mac and the DSN pgbouncer pins the RW canary to.

## 4. Not done / next

- Step 4 needs your go-ahead: creating a NetworkPolicy, even in a scratch namespace, is a change on the live cluster.
  A safe plan: scratch namespace, a deny-all ingress policy on a test pod, verify a client pod is blocked, delete both.
- Read `pg_hba.conf` and the Proxmox firewall rules for the LXC (needs host access).
- Confirm the embedded controller on a node (`iptables-save | grep -c KUBE-NWPLCY`).
- Do not choose Cilium vs staying on the embedded controller until those three are known.
