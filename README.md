# Calcetto del venerdì

Sistema locale per gestire valutazioni, squadre bilanciate, turni in porta e
storico. Tutto in locale: Python 3 + SQLite, nessun servizio a pagamento.

Questo file è l'unica fonte delle regole: se cambiamo qualcosa, si aggiorna qui.

## Se perdi la conversazione

Apri una nuova chat e scrivi:

> Leggi `/home/roblon/Workspace/calcetto/README.md` ed esegui
> `python3 calcetto.py stato`. Poi chiedimi solo il risultato dell'ultima
> partita e i 10 nomi della settimana.

L'assistente deve usare il sistema esistente, non ricostruirlo.

## Regole fisse

- 5 contro 5, 10 giocatori, venerdì ore 17:00, 90 minuti.
- Ruoli: `DIF`, `CEN`, `ATT`. Nessun portiere fisso.
- Porta: 10 turni da 9 minuti, 2 turni a testa (18 minuti a giocatore).
  L'ordine è quello della lista stampata: il primo nome parte in porta.
- Roberto, quando presente, è sempre il primo in porta. I nomi con questa
  precedenza stanno in `primo_porta.txt`, uno per riga.
- Valutazioni: Elo interno con partenza 1500. Il voto mostrato è
  `5 + (Elo − 1500) / 100`, quindi resta sulla scala 1–10.
- Aggiornamento: K=24; K=40 per le prime 5 partite di un giocatore; il margine
  dei gol pesa poco.
- Ogni settimana l'utente fornisce **solo**:
  1. il risultato della partita precedente, nel formato `gol Bianca - gol Scura`;
  2. i 10 nomi della settimana.
- Le due squadre si chiamano **Bianca** e **Scura**. Nei comandi, nei file e
  nelle distinte l'ordine è sempre Bianca–Scura (internamente il database usa
  ancora i codici `A` = Bianca e `B` = Scura).
- Un nome nuovo va aggiunto con voto 1–10 e ruolo, poi si rigenerano le squadre.
- Bilanciamento: si provano tutti i 126 split possibili. Obiettivo: equilibrio
  di forza, ruoli distribuiti, un po' di varietà rispetto alla settimana prima.
- Dati in SQLite (`calcetto.db`), export CSV in `export/`, backup in `backup/`.

## File e cartelle

- `calcetto.py` — programma.
- `calcetto.db` — archivio (fonte di verità per valutazioni e storico).
- `giocatori.csv` — anagrafica iniziale.
- `settimane/AAAA-MM-GG.txt` — nomi della settimana.
- `formazioni/AAAA-MM-GG.txt` — distinta pronta da stampare.
- `primo_porta.txt` — chi parte in porta per primo quando c'è.
- `export/` — CSV leggibili (classifica, partite, storico).
- `backup/` — copie automatiche del database (ultime 40).

## Prima volta (solo se ricostruisci da zero)

Compila `giocatori.csv`:

```
nome,punteggio,ruolo,ruolo_alternativo,note
Mario Rossi,7,DIF,,
Luca Bianchi,6,CEN,ATT,
```

- `punteggio`: 1–10, quanto è forte il giocatore (5 = medio).
- `ruolo`: `DIF`, `CEN` o `ATT`.
- `ruolo_alternativo`, `note`: opzionali.
- Separatore `,` oppure `;`; le righe che iniziano con `#` sono ignorate.

Poi:

```
python3 calcetto.py import
```

## Ogni settimana

1. Metti i 10 nomi in `settimane/AAAA-MM-GG.txt`, uno per riga.
   Se qualcuno chiede di giocare con un altro, crea
   `settimane/AAAA-MM-GG.vincoli.txt` con una riga per gruppo:

   ```
   Daniel = Franko = Ernest
   Daniele = Davide
   ```

   Chi sta sulla stessa riga finisce nella stessa squadra (anche con `+`).
2. Registra il risultato della settimana precedente e genera le squadre:

   ```
   python3 calcetto.py week AAAA-MM-GG --result GOL_BIANCA-GOL_SCURA
   ```

   `GOL_BIANCA-GOL_SCURA` significa **gol Squadra Bianca – gol Squadra Scura**
   (le squadre sono quelle stampate la settimana prima). Esempio: `6-4`, oppure
   `3-3`. Se il risultato è "28-26 per gli scuri", si scrive `26-28`.

3. In output trovi squadre, media voto, probabilità, ruoli e turni in porta.
   La distinta viene scritta in `formazioni/AAAA-MM-GG.txt`.

Se devi rifare le squadre di una settimana già generata, aggiungi `--replace`:

```
python3 calcetto.py week AAAA-MM-GG --replace
```

Attenzione: se quella partita aveva già un risultato, `--replace` la elimina e
le valutazioni vengono ricalcolate senza di essa.

Se un nome non è in archivio il programma si ferma e te lo dice. Aggiungilo con:

```
python3 calcetto.py add "Nome Nuovo" --voto 6 --ruolo CEN
```

e rilancia `week`.

## Comandi

```
python3 calcetto.py stato
python3 calcetto.py classifica
python3 calcetto.py show 2026-12-04
python3 calcetto.py show 2026-12-04 --gk
python3 calcetto.py sheet 2026-12-04
python3 calcetto.py result 2026-12-04 6-4
python3 calcetto.py add "Nome" --voto 6 --ruolo CEN
python3 calcetto.py export
```

Correggere un risultato è sicuro: le valutazioni vengono ricalcolate da zero
dall'intero storico, quindi non restano stati incoerenti.

## Come funziona (in breve)

- Ogni giocatore ha un Elo interno che parte da 1500; il voto mostrato è
  `5 + (Elo − 1500) / 100`.
- Dopo ogni partita chi vince guadagna e chi perde perde, in base a quanto il
  risultato era atteso. I nuovi giocatori si assestano più in fretta (prime 5
  partite). Il margine di gol pesa poco.
- Con 10 giocatori ci sono 126 modi di fare due squadre da 5: il programma li
  prova tutti e sceglie la forza più equilibrata; a parità (entro 6 punti Elo)
  preferisce ruoli distribuiti e un po' di varietà rispetto alla settimana prima.
- In porta: 10 turni da 9 minuti, ogni giocatore esattamente 2 turni (18 minuti).
  L'ordine è quello della lista stampata: il primo nome parte in porta, poi a
  scalare, e dopo cinque turni si riparte dal primo.
- Se un nome è in `primo_porta.txt`, quel giocatore viene messo per primo nella
  sua squadra (e quindi parte in porta) quando è presente.

## Stato

Il punto di partenza è stato il 29/11/2026 con 10 giocatori. Per lo stato
aggiornato usare sempre `python3 calcetto.py stato`; lo storico completo è nel
database e in `export/`.

## Cosa non fare

- Non cambiare scala, ruoli, formato o numero di giocatori senza chiedere.
- Non modificare `calcetto.db` a mano: usare i comandi.
- Non cancellare `backup/` né `primo_porta.txt`.
