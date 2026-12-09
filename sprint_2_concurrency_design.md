# Concurrency Design

## Server Concurrency Architecture & Connection Lifecycle

The server utilizes Python's `selectors` module to manage multiple client connections within a single-threaded, non-blocking event loop. Both the listening socket and client sockets are set to non-blocking mode using `setblocking(False)`. The selector is responsible for monitoring these sockets to check for readiness for reading and writing.

The server accommodates two players per game. It accepts incoming connections through the listening socket, registers each client socket with the selector, and initializes the connection state for each client. The event loop continuously calls `selector.select()` to identify which sockets are ready, handling incoming messages and outgoing data without blocking the main loop.

Incoming messages are formatted as newline-delimited JSON. If messages are incomplete, they remain in the client's input buffer. Outgoing messages are stored in individual output buffers specific to each client. The selector also monitors for `EVENT_WRITE` as long as there are messages queued, which allows the server to handle partial writes without blocking.

When a client connects, the server assigns them a player slot. The first player to connect receives a "WAITING" status. Once the second player connects, both players receive a "JOINED" status along with the initial "STATE_UPDATE."

During gameplay, the server processes players' move requests, validates them, updates the game state, and queues responses for the appropriate clients. If a client intentionally disconnects, the server handles the departure as a forfeit. If a client unexpectedly disconnects during an active game, the server preserves the game state and allows the player 60 seconds to reconnect. The disconnected player's socket is unregistered and closed, but their player ID, original role, board state, active turn, and scores are retained. If the player reconnects using the same player ID within the 60-second window, the server associates the new socket with the original player role and sends a STATE_RESUME message. The message contains the current board state, scores, and the active player information to both connected clients. If the reconnection period expires, the server declares the remaining player the winner by forfeit.

## Thread Safety, Lock Acquisition & State Isolation Strategy

The server operates using a single-threaded event loop, meaning that all changes to the game state occur sequentially within the loop. As a result, there is no need for `threading.Lock` because no other thread can modify the shared state. The design effectively prevents concurrent state mutations and race conditions. Each move's validation and the subsequent state update are completed within the same event-loop handler before any additional game-state operations are processed.

**Shared Resource State Isolation Strategy:**

- **Board (6 rows × 7 columns):** Modified only by the event loop.
- **Active Player and Game Status:** Modified only by the event loop.
- **Connected Client List:** Modified only by the event loop.
- **Client Input and Output Buffers:** Accessed only by the event loop.
- **State Version and Acknowledgment Set:** Modified only by the event loop.
- **Round Scores:** Modified only by the event loop.
- **Disconnected Player Sessions and Reconnection Deadlines:** Moddified only by the event loop.

When the server receives a MOVE request, several conditions are validated: the game status, the sender's turn, the column range (0-6), column capacity, and acknowledgment status. If any of these conditions are not met, the server will return an ERROR without making any changes to the board, turn, or scores.

For valid moves, the server places the token in the lowest available cell and checks for four consecutive tokens in horizontal, vertical, or diagonal patterns. It then determines whether the round should continue, end with a win, or end in a draw.

## Mermaid Sequence Diagram

```mermaid
sequenceDiagram
    actor P1 as Player 1
    participant S as Game Server
    actor P2 as Player 2

    P1->>S: CONNECT
    S-->>P1: LOBBY_WAIT

    P2->>S: CONNECT
    S-->>P1: GAME_START
    S-->>P2: GAME_START
    S-->>P1: STATE_UPDATE (empty board, scores, P1 turn)
    S-->>P2: STATE_UPDATE (empty board, scores, P1 turn)

    P1->>S: MOVE (column 3)
    Note over S: Validate game status, active turn, column range, and available space

    alt Invalid or out-of-turn move
        S-->>P1: ERROR (reason)
    else Valid move
        Note over S: Update board and check for win or draw
        S-->>P1: STATE_UPDATE (updated board, scores, and turn)
        S-->>P2: STATE_UPDATE (updated board, scores, and turn)

        alt Round continues
            P2->>S: MOVE (column 2)
            Note over S: Validate game status, active turn, column range, and available space

            alt Invalid or out-of-turn move
                S-->>P2: ERROR (reason)
            else Valid move
                Note over S: Update board and check for win or draw
                S-->>P1: STATE_UPDATE (updated board, scores, and turn)
                S-->>P2: STATE_UPDATE (updated board, scores, and turn)
            end
        else Player wins or round ends in a draw
            S-->>P1: GAME_OVER (result and winner)
            S-->>P2: GAME_OVER (result and winner)
        end
    end

    opt Unexpected player disconnects during active game
        P1-xS: Connection lost
        Note over S: Preserve board, scores, active turn, player ID, and role
        Note over S: Start 60-second reconnection period

        alt Player reconnects within 60 seconds
            P1->>S: CONNECT (same player ID)
            S-->>P1: STATE_RESUME (board, scores, active player, role)
            S-->>P2: STATE_RESUME (board, scores, active player, role)
            Note over S: Resume the existing game
        else Reconnection period expires
            Note over S: Declare remaining player winner by forfeit
            S-->>P2: GAME_OVER (FORFEIT)
        end
    end

    opt Intentional player disconnects
        P1->>S: DISCONNECT
        Note over S: Handle departure as a forfeit
        S-->>P2: GAME_OVER (FORFEIT)
    end
```

## Move Validation, Turn Enforcement & State Broadcast Flow

When a client sends a `MOVE` request, the server first checks that the round remains active, verifies that the client owns the current turn, ensures the column is within range, and confirms that there is available space in the column. In cases where the move is invalid or made out of turn, the server promptly returns an `ERROR` message to the requesting client without altering the board or changing the active turn.

For a valid move, the server proceeds to update the board, checks for a win or draw condition, and then broadcasts a `STATE_UPDATE` message to both connected clients, including the one who did not make the move. The server handles outgoing messages using non-blocking output buffers to prevent a slow client from hindering the event loop. If the round concludes, a `ROUND_OVER` message is sent to both clients, round scores and the leaderboard are updated in memory, and a `SCORE_UPDATE` notification is broadcast to both clients. After the round has ended, any further moves are rejected by the server.
