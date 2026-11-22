# CampusGPU user guide

CampusGPU lends the university's GPUs, and members' own GPU computers, to anyone at the
university through one website. This page says what each kind of user does, step by step.

| You are | You can |
|---|---|
| A student or a teacher | Book a GPU; get credits from your department; share your own GPU computer |
| A GPU owner (anyone sharing a computer) | Choose when it is shared and who may use it; earn credits |
| A department manager (a teacher or head of department) | Hand out your department's credits; answer requests; see your department's GPU use |
| An admin | Set up departments, managers, budgets, GPU prices and lab PCs; answer any request |

## Credits and prices

- Bookings are paid with credits. **Price = the GPU model's price per hour x GPUs x hours**
  (for example an RTX 3060 at 20 credits per hour for 2 hours = 40 credits). Faculty and students
  can have different price percentages (Admin > Settings).
- You pay when the booking starts. **Unused 15-minute blocks come back** automatically when you
  finish early. If a computer drops out, you get a refund.
- Where credits come from:
  - welcome credits when you join;
  - credits from your department's manager (ask on *Credits*);
  - new credits from an admin;
  - earnings when other people use your shared computer.
- When several GPUs are free, you get the **cheapest one that fits**. If you need a bigger GPU, pick the
  model under *Book > More options*.
- You only wait for GPUs **you can afford**. If no GPU that fits is affordable, the website tells
  you the price and sends you to *Credits*.

## Students and teachers

1. **Request access** on the website: your name, email, a password, your department and what you
   need GPUs for. A lab admin approves it; then **sign in** with your email and password. You start
   with free credits.
2. **Choose your department** in the bar at the top (once). Its manager can then give you credits,
   and you can use lab PCs that are only for your department.
3. **Use a GPU**. You never have to go to the lab: everything happens in your browser.
   - *Open JupyterLab* on the *GPU pool* page gives you a notebook in your browser within a minute.
   - Or open *Book*: (1) a notebook or a script (upload a `.py`, `.ipynb` or `.zip`), (2) how long,
     (3) now or later.
   - *More options* lets you pick a GPU model or PC, or run on several GPUs at once (try several
     settings, or split your data and get one merged result).
   - **Open your notebook in time.** A JupyterLab session nobody opens within 15 minutes of its start
     goes back to the pool, and everything except the first 15 minutes is refunded.
   - **Inside JupyterLab** a small CampusGPU bar shows the time left. Closing the tab does not stop the
     session: open it again from *My sessions*.
   - **Leaving it open does not keep it.** If nothing happens for 30 minutes (no cell runs, no saves,
     the GPU idle), you get a warning at 20 minutes with *I'm still here*; then the GPU goes back
     to the pool and the rest is refunded. Training that keeps the GPU busy is never stopped.
   - **Need more time?** On the session page, *Need more time?* adds 15 minutes to 2 hours when nobody
     has booked the GPU right after you. You pay for the extra time only.
4. **Watch it** under *My sessions*: live output, then *Download results*.
   If the computer your job runs on goes away (it is switched off, or loses the network), the job
   **continues on another GPU by itself** and you are not charged twice. If your script saves its
   progress in the `output` folder (for example a model checkpoint every epoch, written to a
   temporary file and then renamed), it continues from there; otherwise it starts again from the
   beginning. JupyterLab sessions cannot continue: they end with a refund.
5. **Need more credits?** *Credits > Ask for credits*: an amount and what it is for. Your request
   goes to your department's managers, and to the admins. You see the answer on the same page.

## GPU owners

1. *Share a GPU > Make setup link*, then open the link on the computer with the GPU and run it once.
2. Choose:
   - **Sharing**: on, paused or off. Either way **nobody is ever cut off**: a session that is running
     finishes first and nothing new starts; the computer is yours again when it ends. Bookings that
     have not started yet move to another computer, or are cancelled with a full refund.
   - **When**: at any time, or only during set hours (for example 18:00 to 08:00);
   - **Who may use it**: everyone at the university, or only your department.
3. Using your own GPU while it is shared is fine: a session that is about to start takes another
   free GPU if there is one. If you need the computer for longer, choose *Paused*.
4. The price is set by the university for your GPU model. You earn a share of what people pay
   (shown on the page). When you book your own computer through the website you pay the normal
   price and earn nothing from it.

## Department managers

An admin makes you a manager of your department. You then have a *Department* page:

- **Requests**: approve all of it, approve part of it, or decline with a note. Approved credits
  come out of the department budget. You cannot approve your own requests; those go to the admins.
- **Give every member credits**: for example 100 credits each for a course. Everyone gets it or,
  if the budget is too small, nobody does.
- **Members**: each person's balance, GPU-hours and credits spent in the last 30 days; give one
  person credits; remove someone who is not in your department.
- **Budget history**: every credit that came in or went out, and who did it.
- **Fair share**: how much of the pool your department used recently compared with its share.
  Departments that used less go first when the pool is full.
- When the budget runs low: *Credits > Ask for credits > For the department budget*. This goes to
  the admins.

## Admins

0. **To do** (the first tab) lists what needs you: people waiting for approval and credit
   requests (answer them right there), lab PCs that are offline or need the update. Nobody can sign
   themselves up; approved people get the welcome credits. Addresses on the server's admin list
   (`CGPU_ADMIN_EMAILS`) are let in at once.
1. **Departments**: add them (name and short code), give each a budget, and set its share of
   the pool (a share of 2 gets twice the GPU time of a share of 1 when everybody wants GPUs).
2. **People**: put people in departments, tick *Manager* for the teacher or head who hands out
   the department's credits, give credits directly, approve outside users, reset passwords.
3. **Prices and rules > GPU prices**: one line per model, for example "RTX 3060" = 20 and "RTX 4090" = 60. Use
   *Add suggested prices* for the models in the pool. Every computer follows the list
   automatically. To fix one PC's price, type it on *Lab PCs*.
4. **Lab PCs**: add university computers with a setup link, take them out for maintenance, or
   limit one to a department.
5. **Credit requests** appear under *To do*: requests from people without a department, managers'
   own requests, and requests for department budgets. **Records > Run the check** verifies the books:
   every balance matches its history, every transfer adds up, every approved request was paid exactly once.
6. **Prices and rules**: credits (welcome credits, price percentages), bookings (length, how far
   ahead), sessions nobody uses (no-show and idle times). Queue and fairness settings are folded
   away; they are usually fine as they are.
7. There is no "buy credits" on the public site: credits come from managers and admins. (The demo
   payment page exists only for local demos.)
