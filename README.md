# VPS Deals

VPS Deals compares verifiable U.S. virtual server prices in USD. Each listing links to a provider’s official price source and explains its billing basis. It starts with DigitalOcean, Akamai Linode, and OVHcloud US.

The primary site is [VPS Deals](https://vps-deals.com/). The original Cloudflare Pages address remains available at [vps-deals-promo-radar-58j.pages.dev](https://vps-deals-promo-radar-58j.pages.dev/). The primary origin is recorded in [.ilang/site.ilang](.ilang/site.ilang) and used in canonical links, robots.txt, and the sitemap.

## Run

Requires Python 3.11 or newer and its standard library.

~~~sh
python scraper.py
python build.py
~~~

`scraper.py` writes `data/offers.json`. `build.py` builds an independent static copy into `site/`. An unconfigured local build is marked noindex. Prices are withdrawn after an unsuccessful per-provider verification or when their last verification is too old. If all sources fail, the run fails and retains the last collected data for diagnosis. It does not publish a fabricated or empty replacement.

## Deploy

Connect the public repository to a Cloudflare Pages **Git** project. Set production branch `main`, build command `python3 build.py`, and output directory `site`. Set `domain` and `base_url` to the production origin in the I-Lang configuration, then verify canonical URLs and the sitemap against the custom domain. Keep the deployment credential outside the project.

The GitHub Actions workflow starts at minute 17 every six hours in UTC, supports manual dispatch, and uses GitHub’s built-in CI token to commit the fresh dataset. The generated Pages copy is rebuilt from that commit. There is no visitor-side inference or provider API key. The cron setting in the I-Lang config is checked against the workflow to prevent the two schedules from drifting. The site applies a 48-hour freshness cutoff when a build runs. Monitor scheduled runs because GitHub can disable schedules on inactive public repositories and an already deployed static copy does not change while builds are paused.

## Editorial and revenue disclosure

Public listed monthly rates, monthly caps, and conditional starting prices use distinct labels. There are no claimed discounts unless a provider source verifies both the price and its terms. Billing conditions, taxes, regional prices, and live availability should be confirmed at checkout.

Only add an approved provider affiliate URL to the matching configuration row. The build adds the affiliate disclosure and `rel="sponsored"` to the referral link while maintaining the plain official source. The repository can later host explicitly disclosed sponsor placements without altering the sort order. A paid program or transfer of the site remains a separate decision by the owner.

Site rules are described in I-Lang in [.ilang/site.ilang](.ilang/site.ilang). Protocol documentation is at [ilang.ai](https://ilang.ai/).
