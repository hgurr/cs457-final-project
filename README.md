# cs457-final-project

## Project Description
This project implements a multiplayer Connect Four game using Python and TCP socket communication. Two players connect to a central game server and play against each other through a command-line client. The server manages player connections, game turns, board updates, and game outcomes.

## Requirements
- Python 3
- Cisco Modeling Labs
- Python standard library

## Setup
1. Open the `cs457-final-project` project folder.
2. Make sure Python 3 is installed.
3. Open a terminal in the `cs457-final-project` folder.

## Execution Instructions
**1. Start the server**

Run the following command from the `cs457-final-project` folder on the machine hosting the server:

```bash
python3 server.py -p 8080
```

**2. Connect the first client**

```bash
python3 client.py -i server.gurr.edu -p 8080
```

**3. Connect the second client**

Run the same client command from another terminal or machine to connect the second player.

Once both players are connected, the server starts the game.

# CLI Flags
**Server**
| Flag | Description |
|---|---|
| `-p` `--port` | Port number on which the server listens. |

**Client**
| Flag | Description |
|---|---|
| `-i` `--hostname` | Hostname or IP address of the game server. |
| `-p` `--port` | Port number used to connect to the server. Valid range: 1024–65535. |

# Repository layout

```text
cs-final-project/
├── client.py
├── README.md
├── server.py
├── sprint_0_sow.md
├── sprint_1_ai_prompts.md
├── sprint_1_fsm_specification.md
├── sprint_1_protocol_blueprint.md
├── sprint_2_concurrency_design.md
├── sprint_4_dns lookup.pcap
├── sprint_4_network_report.pdf
├── sprint_4_topology.ymal
├── sprint_5_degraded_network.pacp
├── sprint_5_report.pdf
└── sprint_5_video_walkthrough.mp4
```
