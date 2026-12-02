# Speaker notes for Shuyu · Limitations and Challenges

**Aim for about 1½–2 minutes.** The passages in quotes are for delivery. The “Main idea” notes explain the reasoning for rehearsal and questions.

### Slide 39 · Contents

**Main idea:** Close by separating two questions. How well would the model perform under different conditions, and what would it take to run the service in practice?

“To close, I’ll cover what we still need to test in the model and what it would take to run the service in practice.”

### Slide 40 · Technical Limitations

**Main idea:** The gains and solve time depend on the scenario, the model assumptions and the objective.

- **Generalisability.** Ten simulated days with a small fleet show how the planner behaves in this setting. Different demand patterns or disruptions could change when and where aircraft are scarce. Testing against a stronger dispatch rule would also show how much of the gain comes from using the MILP.
- **Real-time scalability.** The test case solved in about 0.3 seconds. More aircraft and requests mean more possible assignments, especially at busy times. What matters in operation is whether the replanner can consistently produce a usable plan within five minutes while honouring confirmed bookings.
- **Pooling.** One passenger per flight makes each booking a separate assignment. With pooling, the planner would also need to choose who can share a flight, check seat capacity and find a departure time that works for everyone. That changes both fleet utilisation and the size of the planning problem.
- **Objective weights.** The weighted objective sets how much the planner values shorter waits, fewer rejections and lower emissions. A stronger carbon penalty can discourage an empty flight that would otherwise move an aircraft into position to serve a later request. The weight therefore affects which passengers get served.

“The model solved quickly in our small test case, but we need to see whether it still delivers a usable plan every five minutes with a larger fleet or disrupted demand. Pooling would add the decision of who can travel together. The results also depend on how much weight we give to waiting, rejected bookings and CO₂.”

### Slide 41 · Operational and Business Challenges

**Main idea:** Serving more requests is one measure of success. A live service also needs to cover its costs, deliver reliable access and agree on who makes operational decisions.

- **Economics.** The roughly 16 empty flights per day can put aircraft where they can pick up more passengers. Each empty leg incurs costs and earns no fare on that leg. The business question is whether the extra paying trips cover those costs, especially with just one passenger per occupied flight.
- **Reliability.** The central planner served about 89% of all requests and 81% of same-day requests. Those averages cover different sets of requests. Breaking refusals down by vertiport and time would show whether the same places or periods face repeated shortages.
- **Carbon and charging.** The assumed grid profile drives the estimated benefit of shifting charging. Test with actual local grid data, compare total emissions at similar service levels, and check whether charger availability and battery wear affect what can be done.
- **Shared decisions.** A workable schedule depends on the booking platform, fleet operator and vertiports having current information about requests, aircraft and capacity. They also need to agree with NATS on who allocates slots and who acts when a flight is cancelled or diverted.

“The central planner served about 89% of requests, with roughly 16 empty flights a day. We’d want to check whether the extra fares cover those flights and whether refusals cluster at particular sites or times. Before deployment, we’d also need real grid data and clear agreement on who shares information, allocates slots and handles disruptions.”
