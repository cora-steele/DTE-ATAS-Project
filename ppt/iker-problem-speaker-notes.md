# Speaker notes for Iker · The Problem

**Aim for about 3–4 minutes** for your part of Section 2. Use slides 4 and 9 as short transitions, then pick up again on slide 12.

## Framing the problem

### Slide 4 · Contents

**Main idea:** Move from the introduction to the operating problem.

“We’ve introduced urban air taxis. Now let’s look at what it takes to run a service.”

### Slide 5 · The Problem

**Main idea:** Carry as many passengers as possible while keeping the service safe, reliable and viable.

“An air-taxi service has to match passenger demand with aircraft, vertiports and charging capacity. We want to see how much demand the system can serve, which decisions could be made locally, and how the way we operate the fleet affects emissions.”

### Slide 6 · Dimensions Involved

**Main idea:** Planning sets up the service. Operational control adapts it as conditions change.

“The top of the diagram shows the demand and infrastructure we start with. Planning sets schedules, positions aircraft and allocates capacity. During operations, new requests and delays can change that plan. The decisions affect both passenger experience and energy use.”

### Slide 7 · Subproblems and Methods

**Main idea:** A decision in one part of the system can change what is possible elsewhere.

“An empty flight can put an aircraft where passengers need it, but it uses battery and takes up a landing slot. So the fleet, passenger and energy decisions need to fit together.”

### Slide 8 · Subproblems and Methods

**Main idea:** The highlighted problems set the scope for the planning model.

“The network determines which trips can be offered. Within that network, we focus on how to assign and reposition aircraft, keep passenger waits down and plan charging. We use optimisation to make those decisions together under explicit constraints.”

### Slide 9 · Subproblems and Methods

**Main idea:** Hand over to the two operational examples.

“Before we get into the planning model, we’ll look at two operational problems that shape what the service can do.”

### Slide 12 · Subproblems and Methods

**Main idea:** Return to the scheduling and resource allocation problem.

“Let’s come back to fleet planning. We need to decide which bookings to serve and how to make the aircraft and charging schedule work. An earlier air-taxi study gives us a starting point.”

## The study that motivated our formulation

### Slide 13 · Starting Point: an Air-Taxi Study from Uber

**Main idea:** The study connects booking decisions to the constraints of running an electric fleet.

“Bennaceur, Delmas and Hamadi ask how an operator can accept bookings while keeping passenger waits under control. That is close to our problem because aircraft may need to fly empty to pick people up, and they also need time to recharge.”

### Slide 14 · How Their System Works

**Main idea:** A new booking goes through two planning stages before the system accepts it.

“First, the system groups compatible bookings and sets departure times. Then it checks whether the fleet can operate those flights and recharge in time. If it finds a feasible plan within the time budget, it accepts the booking. Otherwise, it keeps the existing plan.”

### Slide 15 · Their Model: Two Optimisation Stages

**Main idea:** The first stage builds the flight schedule. The second takes that schedule as given.

“On the left, the first stage tries to use fewer flights and reduce weighted passenger waiting, within seat and timing limits. On the right, the second stage assigns aircraft and plans charging. Its priorities are to cover the flights, limit fast charging and then reduce operating costs.”

### Slide 16 · What We Kept and What We Changed

**Main idea:** Our model makes fleet and charging decisions jointly and revises the plan every five minutes.

“We kept maximum passenger waits, empty repositioning and charging as part of the plan. Our model decides together whom to serve, where to move aircraft and when to charge. It also accounts for vertiport capacity, battery reserves and how the carbon intensity of electricity changes through the day. That brings us to our formulation.”

## If asked about the methodology

- **Why two stages in the study?** Grouping bookings produces a flight schedule. The fleet planner then tests whether individual aircraft can cover it while meeting turnaround and battery constraints.
- **Why plan jointly in our model?** A passenger assignment changes where the aircraft ends up and how much battery it has left. A single mixed-integer linear programme (MILP) can consider those consequences when choosing flights, repositioning and charging. It plans on a given network and updates as new bookings arrive.
