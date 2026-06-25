#!/bin/bash
source /sandbox/project/.env
echo "BOB=${STRIPE_SECRET_KEY_BOB:0:15}"
echo "ALICE=${STRIPE_SECRET_KEY_ALICE:0:15}"
